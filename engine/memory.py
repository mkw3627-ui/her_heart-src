# -*- coding: utf-8 -*-
"""向量记忆对接 —— **只读**接入宿主原生记忆库，并把检索结果变成先验。

数据源（全部是宿主自己的 HTTP 接口，不读也不写记忆库文件）
--------------------------------------------------------
记忆服务（端口取 ``config.MEMORY_SERVER_PORT``，默认 48912）::

    POST /query_memory/<persona>          # 原生检索：返回带 score 的 facts / reflections
    GET  /get_recent_history/<persona>    # 原生最近对话摘要（保留但不用于 tick）
    GET  /last_conversation_gap/<persona> # 原生「距上次对话多少秒」
    GET  /health

主服务（端口取 ``config.MAIN_SERVER_PORT``，默认 48911）::

    GET /api/characters/current_catgirl                 # 当前角色名 = 记忆库 persona
    GET /api/memory/recent_file?filename=recent_<角色>.json  # 原生最近消息
    GET /api/proactive/mode                             # 原生主动模式（focus → busy）
    GET /api/storage/location/status                    # 原生数据根目录（诊断用）
    POST /api/emotion/analysis                          # 原生心境识别（文本 → emotion）

``/api/emotion/analysis`` 是宿主自己写的一条**分析**接口（只回 emotion/confidence，
不落库），不是记忆写入；它要求 CSRF，令牌从插件服
``/security/csrf-token`` 取（主服与本插件同属一个宿主进程），并带
``Origin`` / ``Referer`` 头。拿不到就如实返回 ``ok: False``，mood 保持 ``None``。

只读保证（三重）
----------------
1. 两个客户端都带**路径白名单**（``_ALLOWED``），白名单外的请求直接抛
   ``ValueError``，写接口（scoped_facts / scoped_forget / process / reflect …）
   永远走不到网络上。
2. 本模块**不打开任何文件**，不落盘、不建索引、不缓存到记忆库。
3. 调用方 ``__init__.py`` 只把检索结果放进 perceptions，记忆库内容不改一个字节。

原生检索返回的是宿主侧算好的 ``score``（宿主自带 embedding 模型
``data/embedding_models/local-text-retrieval-v1``），本模块**不自建向量索引**，
只消费原生排序结果；若接口不可用则如实返回 ``ok: False``，不伪造记忆。
"""

from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

__all__ = [
    "EMOTION_MOOD",
    "HostReadOnlyClient",
    "MemoryClient",
    "MEMORY_ACTION_KEYWORDS",
    "MoodClient",
    "build_query",
    "derive_priors",
    "emotion_to_mood",
    "resolve_base_url",
]

# ── 宿主原生 emotion → 心境坐标（valence -1..1, arousal 0..1, 中性 0.5）──
EMOTION_MOOD = {
    "happy": (0.72, 0.62),
    "joy": (0.72, 0.62),
    "excited": (0.80, 0.80),
    "surprise": (0.60, 0.70),
    "neutral": (0.50, 0.45),
    "sad": (0.22, 0.28),
    "angry": (0.25, 0.80),
    "fear": (0.30, 0.70),
    "anxious": (0.30, 0.65),
    "disgust": (0.30, 0.55),
    "tired": (0.40, 0.20),
}

# ── 记忆文本 → 动作 的关键词映射（自实现，不依赖任何外部检索库）──
MEMORY_ACTION_KEYWORDS = {
    "music.practice": ("唱", "练歌", "录音", "音轨", "副歌", "尾音", "重录"),
    "music.play": ("听歌", "放歌", "音乐", "歌曲"),
    "memory.organize": ("记忆", "回忆", "整理", "文件夹", "备忘录", "记录"),
    "mood.reflect": ("心情", "难过", "累", "情绪", "不开心", "安慰"),
    "goal.plan": ("计划", "安排", "明天", "准备", "打算"),
    "speak.greet": ("想你", "陪着", "抱", "亲", "早安", "晚安"),
}

_QUERY_MAX_CHARS = 120
_PRIOR_MAX = 0.20
# 情绪置信度低于此值视为「读不准」，心境留空而不是硬猜。
_MOOD_MIN_CONFIDENCE = 0.5

_RESOLVE_LOCK = threading.Lock()
_RESOLVE_CACHE: dict[str, tuple[float, str]] = {}
_RESOLVE_TTL = 60.0


# ══════════════════════════════════════════════════════════════════════
# 端口/基址探测（宿主端口重启后会变，每次都允许重新探测）
# ══════════════════════════════════════════════════════════════════════

def _config_port(name: str, default: int) -> int:
    try:
        import config  # 宿主原生配置包；插件进程里可直接导入

        return int(getattr(config, name))
    except Exception:
        return default


def _probe(base_url: str, probe_path: str, timeout: float) -> bool:
    try:
        with urllib.request.urlopen(base_url + probe_path, timeout=timeout) as resp:
            return 200 <= int(resp.status) < 300
    except Exception:
        return False


def resolve_base_url(
    cache_key: str,
    port_name: str,
    default_port: int,
    probe_path: str,
    timeout: float = 0.8,
) -> str:
    """返回可用基址（带 60s 缓存）。先信宿主常量，再按邻近端口兜底探测。"""
    now = time.time()
    with _RESOLVE_LOCK:
        cached = _RESOLVE_CACHE.get(cache_key)
        if cached and now - cached[0] < _RESOLVE_TTL:
            return cached[1]

    candidates: list[int] = []
    configured = _config_port(port_name, default_port)
    if configured > 0:
        candidates.append(configured)
    for port in range(default_port - 2, default_port + 9):
        if 0 < port and port not in candidates:
            candidates.append(port)

    found = ""
    for port in candidates:
        base = "http://127.0.0.1:%d" % port
        if _probe(base, probe_path, timeout):
            found = base
            break

    with _RESOLVE_LOCK:
        _RESOLVE_CACHE[cache_key] = (now, found)
    return found


# ══════════════════════════════════════════════════════════════════════
# 只读 HTTP 基类
# ══════════════════════════════════════════════════════════════════════

class _ReadOnlyHTTP:
    """白名单只读客户端。子类填 ``_ALLOWED_PATHS`` / ``_POST_PATHS``。"""

    _ALLOWED_PATHS: tuple[str, ...] = ()
    # 语义只读、但宿主实现成 POST 的「分析类」接口；默认空 = 一律拒绝 POST。
    _POST_PATHS: tuple[str, ...] = ()

    def __init__(self, base_url: str = "", timeout: float = 2.0):
        self.base_url = base_url or ""
        self.timeout = timeout

    # 单独抽成方法：单测直接替换它，不需要真网络
    def _http(self, method: str, url: str, payload, timeout: float):
        data = None
        headers = {}
        if payload is not None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(url, data=data, headers=headers, method=method)
        with urllib.request.urlopen(request, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")

    def _request(self, method: str, path: str, payload=None, timeout: float | None = None):
        method = method.upper()
        if method not in ("GET", "POST"):
            raise ValueError("read_only_client: method %s not allowed" % method)
        if not any(path == allowed or path.startswith(allowed) for allowed in self._ALLOWED_PATHS):
            raise ValueError("read_only_client: path %s not in read-only allowlist" % path)
        # 只有「查询/分析」允许 POST；写接口不在白名单里，永远到不了这里
        if method == "POST" and not (
            path.startswith("/query_memory/")
            or any(path.startswith(allowed) for allowed in self._POST_PATHS)
        ):
            raise ValueError("read_only_client: POST %s is not a query" % path)
        if not self.base_url:
            return 0, ""
        try:
            return self._http(method, self.base_url + path, payload, timeout or self.timeout)
        except urllib.error.HTTPError as exc:
            return exc.code, ""
        except Exception:
            return 0, ""


# ══════════════════════════════════════════════════════════════════════
# 记忆服务客户端（检索）
# ══════════════════════════════════════════════════════════════════════

class MemoryClient(_ReadOnlyHTTP):
    _ALLOWED_PATHS = (
        "/query_memory/",
        "/get_recent_history/",
        "/last_conversation_gap/",
        "/get_persona/",
        "/health",
    )

    def __init__(self, base_url: str = "", persona: str = "", timeout: float = 2.0):
        super().__init__(base_url, timeout)
        self.persona = str(persona or "").strip()

    @staticmethod
    def _persona_path(persona: str) -> str:
        return urllib.parse.quote(str(persona or "").strip(), safe="")

    def query(self, text: str, limit: int = 6, budget_ms: int = 1500) -> dict:
        """原生检索。返回 ``{"ok", "results", "elapsed_ms", "error"}``。"""
        query_text = str(text or "").strip()
        if not query_text or not self.persona:
            return {"ok": False, "results": [], "error": "empty query or persona"}
        status, body = self._request(
            "POST",
            "/query_memory/%s" % self._persona_path(self.persona),
            {"query": query_text[:_QUERY_MAX_CHARS], "budget_ms": int(budget_ms)},
            timeout=max(self.timeout, 3.0),
        )
        if status != 200 or not body:
            return {"ok": False, "results": [], "error": "memory query http %s" % status}
        try:
            payload = json.loads(body)
        except json.JSONDecodeError:
            return {"ok": False, "results": [], "error": "memory query bad json"}
        results = payload.get("results") if isinstance(payload, dict) else None
        items = [item for item in results if isinstance(item, dict)] if isinstance(results, list) else []
        return {
            "ok": True,
            "results": items[: max(int(limit), 1)],
            "elapsed_ms": float(payload.get("elapsed_ms") or 0.0),
            "error": "",
        }

    def recent_history(self, max_chars: int = 400) -> str:
        status, body = self._request("GET", "/get_recent_history/%s" % self._persona_path(self.persona))
        if status != 200:
            return ""
        return body[: max(int(max_chars), 0)]

    def conversation_gap(self) -> float | None:
        status, body = self._request("GET", "/last_conversation_gap/%s" % self._persona_path(self.persona))
        if status != 200 or not body:
            return None
        try:
            payload = json.loads(body)
            gap = float(payload.get("gap_seconds"))
        except (ValueError, TypeError, json.JSONDecodeError):
            return None
        return gap if gap >= 0 else None

    def health(self) -> bool:
        status, _ = self._request("GET", "/health")
        return status == 200


# ══════════════════════════════════════════════════════════════════════
# 主服务客户端（感知）
# ══════════════════════════════════════════════════════════════════════

class HostReadOnlyClient(_ReadOnlyHTTP):
    _ALLOWED_PATHS = (
        "/api/characters/current_catgirl",
        "/api/memory/recent_file",
        "/api/memory/recent_files",
        "/api/music/search",
        "/api/proactive/mode",
        "/api/storage/location/status",
        "/health",
    )

    def get_json(self, path: str, params: dict | None = None, timeout: float = 1.5):
        if params:
            path = path + "?" + urllib.parse.urlencode(params)
        status, body = self._request("GET", path, timeout=timeout)
        if status != 200 or not body:
            return {}
        try:
            return json.loads(body)
        except json.JSONDecodeError:
            return {}

    def current_catgirl(self) -> str:
        payload = self.get_json("/api/characters/current_catgirl")
        return str(payload.get("current_catgirl") or "").strip()

    def recent_messages(self, persona: str) -> tuple[str, list]:
        """原生读取 recent_<persona>.json。返回 (fingerprint, messages)。"""
        name = str(persona or "").strip()
        if not name:
            return "", []
        payload = self.get_json(
            "/api/memory/recent_file",
            params={"filename": "recent_%s.json" % name},
            timeout=2.0,
        )
        if not payload:
            return "", []
        fingerprint = str(payload.get("fingerprint") or "")
        raw = payload.get("content")
        messages: list = []
        if isinstance(raw, str):
            try:
                loaded = json.loads(raw)
                if isinstance(loaded, list):
                    messages = loaded
            except json.JSONDecodeError:
                messages = []
        elif isinstance(raw, list):
            messages = raw
        return fingerprint, messages

    def proactive_mode(self) -> str:
        payload = self.get_json("/api/proactive/mode")
        return str(payload.get("mode") or "").strip().lower()

    def search_music(self, query: str, limit: int = 5) -> dict:
        """宿主原生搜歌（只读 GET）。返回 ``{"ok","track","tracks","error"}``。"""
        text = str(query or "").strip()
        if not text:
            return {"ok": False, "track": None, "tracks": [], "error": "empty query"}
        payload = self.get_json(
            "/api/music/search",
            params={"query": text[:200], "limit": max(1, min(int(limit), 10))},
            timeout=20.0,
        )
        if not payload or not payload.get("success"):
            return {
                "ok": False,
                "track": None,
                "tracks": [],
                "error": str(payload.get("message") or payload.get("error") or "search failed"),
            }
        tracks = [item for item in (payload.get("data") or []) if isinstance(item, dict) and item.get("url")]
        best = payload.get("best_match")
        track = None
        if isinstance(best, dict) and best.get("url"):
            track = best
        elif tracks:
            track = tracks[0]
        return {"ok": bool(track), "track": track, "tracks": tracks, "error": "" if track else "no match"}

    def storage_root(self) -> str:
        payload = self.get_json("/api/storage/location/status")
        return str(payload.get("effective_root") or "").strip()


# ══════════════════════════════════════════════════════════════════════
# 主服务客户端（心境识别，语义只读、接口是 POST）
# ══════════════════════════════════════════════════════════════════════

class MoodClient(_ReadOnlyHTTP):
    """宿主原生 ``POST /api/emotion/analysis``：文本 → emotion/confidence。

    宿主把它做成 POST 且要 CSRF，所以这里**唯一**被允许的写方法是这一条分析接口；
    令牌从插件服 ``/security/csrf-token`` 取，并带 ``Origin`` / ``Referer``。
    任何失败都只是 ``ok: False``（mood 保持 ``None``），绝不猜情绪、不落库。
    """

    _ALLOWED_PATHS = ("/api/emotion/analysis",)
    _POST_PATHS = ("/api/emotion/analysis",)
    _CSRF_TTL = 300.0

    def __init__(self, base_url: str = "", csrf_base_url: str = "", timeout: float = 3.0):
        super().__init__(base_url, timeout)
        self.csrf_base_url = str(csrf_base_url or "").rstrip("/")
        self._csrf_token = ""
        self._csrf_at = 0.0

    def _token(self) -> str:
        now = time.time()
        if self._csrf_token and now - self._csrf_at < self._CSRF_TTL:
            return self._csrf_token
        if not self.csrf_base_url:
            return ""
        try:
            status, body = self._http(
                "GET", self.csrf_base_url + "/security/csrf-token", None, self.timeout
            )
        except Exception:
            return ""
        token = ""
        if status == 200 and body:
            try:
                token = str(json.loads(body).get("csrf_token") or "")
            except (json.JSONDecodeError, AttributeError):
                token = ""
        if token:
            self._csrf_token = token
            self._csrf_at = now
        return token

    def _http(self, method: str, url: str, payload, timeout: float):
        data = None
        headers = {}
        if payload is not None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if method == "POST" and self.base_url and url.startswith(self.base_url):
            # 主服的同源校验：必须带 Origin + Referer，并附 CSRF 令牌
            headers["Origin"] = self.base_url
            headers["Referer"] = self.base_url + "/chat"
            token = self._token()
            if token:
                headers["X-CSRF-Token"] = token
        request = urllib.request.Request(url, data=data, headers=headers, method=method)
        with urllib.request.urlopen(request, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")

    def analyze(self, text: str, timeout: float | None = None) -> dict:
        """返回 ``{"ok", "emotion", "confidence", "error"}``。"""
        query = str(text or "").strip()
        if not query or not self.base_url:
            return {"ok": False, "emotion": "", "confidence": 0.0, "error": "empty text or base"}
        payload = {"text": query[:200]}
        token = self._token()
        if token:
            payload["_csrf_token"] = token
        status, body = self._request(
            "POST", "/api/emotion/analysis", payload, timeout=timeout or self.timeout
        )
        if status == 403:  # 令牌过期：强制换一次再试
            self._csrf_at = 0.0
            token = self._token()
            if token:
                payload["_csrf_token"] = token
            status, body = self._request(
                "POST", "/api/emotion/analysis", payload, timeout=timeout or self.timeout
            )
        if status != 200 or not body:
            return {"ok": False, "emotion": "", "confidence": 0.0, "error": "emotion http %s" % status}
        try:
            data = json.loads(body)
        except json.JSONDecodeError:
            return {"ok": False, "emotion": "", "confidence": 0.0, "error": "emotion bad json"}
        if not isinstance(data, dict):
            return {"ok": False, "emotion": "", "confidence": 0.0, "error": "emotion bad payload"}
        try:
            confidence = float(data.get("confidence") or 0.0)
        except (TypeError, ValueError):
            confidence = 0.0
        return {
            "ok": True,
            "emotion": str(data.get("emotion") or "").strip().lower(),
            "confidence": confidence,
            "error": "",
        }

    def mood(self, text: str, timeout: float | None = None):
        """分析文本并换算成 ``{"valence", "arousal"}``；拿不准就返回 ``None``。"""
        result = self.analyze(text, timeout=timeout)
        if not result.get("ok"):
            return None
        return emotion_to_mood(result.get("emotion"), result.get("confidence"))


# ══════════════════════════════════════════════════════════════════════
# 纯函数：检索结果 → 先验 / 查询词
# ══════════════════════════════════════════════════════════════════════

def emotion_to_mood(emotion, confidence, default=None):
    """原生 emotion 标签 → 心境坐标，按置信度向中性收缩；拿不准返回 ``default``。

    纯函数：宿主只给标签与置信度，坐标换算规则写在这里，便于单测与复核。
    """
    base = EMOTION_MOOD.get(str(emotion or "").strip().lower())
    if base is None:
        return default
    try:
        weight = float(confidence)
    except (TypeError, ValueError):
        return default
    weight = max(0.0, min(1.0, weight))
    if weight < _MOOD_MIN_CONFIDENCE:
        return default
    return {
        "valence": round(0.5 + (base[0] - 0.5) * weight, 3),
        "arousal": round(0.5 + (base[1] - 0.5) * weight, 3),
    }


def derive_priors(facts: list, limit: int = 6) -> dict:
    """把检索命中映射成 ``{action: 先验 0..0.20}``，并保留命中说明。

    排名越靠前权重越高（``1/(1+rank)``），同名动作累加后封顶 0.20。
    这是「记忆 → 信念」的唯一换算点，纯函数，无 I/O。
    """
    priors: dict[str, float] = {}
    matched: list[dict] = []
    for rank, fact in enumerate(list(facts or [])[: max(int(limit), 0)]):
        if not isinstance(fact, dict):
            continue
        text = str(fact.get("text") or "")
        if not text:
            continue
        weight = 1.0 / (1.0 + rank)
        for action in sorted(MEMORY_ACTION_KEYWORDS):
            keyword = next((kw for kw in MEMORY_ACTION_KEYWORDS[action] if kw in text), None)
            if keyword is None:
                continue
            priors[action] = priors.get(action, 0.0) + 0.10 * weight
            matched.append(
                {
                    "action": action,
                    "keyword": keyword,
                    "rank": rank,
                    "text": text[:80],
                }
            )
    return {
        "priors": {action: round(min(value, _PRIOR_MAX), 4) for action, value in priors.items()},
        "matched": matched[:8],
    }


def build_query(texts, fallback: str = "") -> str:
    """用最近的人类发言拼查询词；没有就退回 fallback / 空串。"""
    parts: list[str] = []
    for text in list(texts or []):
        cleaned = " ".join(str(text or "").split())
        if cleaned:
            parts.append(cleaned)
    if not parts:
        return str(fallback or "")[:_QUERY_MAX_CHARS]
    return "；".join(parts)[:_QUERY_MAX_CHARS]
