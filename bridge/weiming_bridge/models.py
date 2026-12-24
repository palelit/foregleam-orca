"""模型名归一和缩写（PROTOCOL.md 第三部分）。

    clean_id("openrouter/qwen/qwen3-coder-480b-a35b-instruct:free") == "qwen3-coder-480b-a35b-instruct"
    names("qwen3-coder-480b-a35b-instruct") -> name "Qwen3 Coder 480B", short "Qwen3 Coder", tiny "Q3C"

三档长度：name（完整）、short（≤ 12 字符）、tiny（≤ 6 字符）。同一份载荷里 short / tiny 重名时，
自动生成的那一方多保留一段（尺寸、限定词）来区分，仍然重名就加数字。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

SHORT_MAX = 12
TINY_MAX = 6

# OpenRouter 的变体后缀（:free 等）
ROUTE_VARIANTS = {"free", "beta", "nitro", "floor", "online", "extended", "thinking", "exacto"}
# 本地量化 / 打包标记
QUANT = re.compile(r"^(?:i?q\d(?:_[0-9a-z]+)*|f16|fp16|bf16|f32|fp32|fp8|fp4|nvfp4|mxfp4|int4|int8|w4a16|w8a8|"
                   r"[2348]bit|gguf|ggml|awq|gptq|exl2|mlx|qat|latest)$")
BEDROCK_PREFIX = re.compile(r"^(?:(?:us|eu|apac|global|jp|au|ca)\.)?(?:anthropic|meta|amazon|mistral|cohere|ai21|"
                            r"deepseek|qwen|openai|moonshot|writer|minimax)\.")

# 路由前缀里的厂商名（openrouter/<厂商>/<模型>）
VENDOR_HINT = {"anthropic": "anthropic", "openai": "openai", "google": "google", "deepseek": "deepseek",
               "deepseek-ai": "deepseek", "qwen": "qwen", "moonshotai": "moonshot", "moonshot": "moonshot",
               "z-ai": "zhipu", "zai": "zhipu", "zai-org": "zhipu", "zhipuai": "zhipu", "thudm": "zhipu",
               "minimax": "minimax", "minimaxai": "minimax", "meta-llama": "meta", "mistralai": "mistral",
               "x-ai": "xai", "bytedance": "bytedance", "baidu": "baidu", "tencent": "tencent"}


def clean_id(raw: str) -> str:
    """去掉路由前缀、日期戳、-latest / -preview、:free、本地量化标记，返回小写的规范 id。"""
    s = (raw or "").strip()
    s = re.sub(r"\[[^\]]*\]$", "", s)          # claude-opus-4-6[1m]
    if "/" in s or "\\" in s:                 # openrouter/qwen/x、hf.co/unsloth/x、本地模型文件路径
        s = re.split(r"[/\\]", s.rstrip("/\\"))[-1]
    s = s.lower()
    s = BEDROCK_PREFIX.sub("", s)                # us.anthropic.claude-…
    s = re.sub(r"-v\d+:\d+$", "", s)            # bedrock 的 -v1:0
    s = re.sub(r"@.*$", "", s)                   # vertex 的 @20261101 / @2026-11-01
    if ":" in s:
        base, tag = s.split(":", 1)
        kept = [t for t in re.split(r"[-:]", tag)
                if t and t not in ROUTE_VARIANTS and not QUANT.match(t) and not t.isdigit()]
        s = "-".join([base] + kept)
    tokens = []
    for t in re.split(r"[-\s]+", s):  # 先按 - 分，量化标记里有下划线（q4_k_m）
        t = re.sub(r"\.(?:i?q\d(?:_[0-9a-z]+)*|gguf|ggml|f16|bf16|fp16|fp8)$", "", t)
        if t and not QUANT.match(t):
            tokens.extend(x for x in t.split("_") if x)
    tokens = tokens or [s]

    def plausible_date4(t: str) -> bool:
        a, b = int(t[:2]), int(t[2:])
        return (1 <= a <= 12 and 1 <= b <= 31) or (23 <= a <= 29 and 1 <= b <= 12)

    changed = True
    while changed and len(tokens) > 1:
        changed = False
        last = tokens[-1]
        if last in ("latest", "preview"):
            tokens.pop(); changed = True
        elif re.fullmatch(r"20\d{6}", last):
            tokens.pop(); changed = True
        elif (len(tokens) > 3 and re.fullmatch(r"\d{2}", last) and re.fullmatch(r"\d{2}", tokens[-2])
              and re.fullmatch(r"20\d{2}", tokens[-3])):
            del tokens[-3:]; changed = True
        elif (len(tokens) > 3 and re.fullmatch(r"\d{2}", last) and re.fullmatch(r"\d{2}", tokens[-2])
              and tokens[-3] in ("preview", "exp")):
            del tokens[-2:]; changed = True
        elif len(tokens) > 2 and re.fullmatch(r"\d{4}", last) and plausible_date4(last):
            tokens.pop(); changed = True
    return "-".join(tokens)


# ------------------------------------------------------------------ 名称生成

@dataclass
class Brand:
    display: str
    abbr: str | None     # short 里放不下时用的缩写
    tiny: str            # tiny 里的前缀
    style: str           # hyphen: GPT-6.2 / attach: Qwen3 / space: DeepSeek V4.1
    provider: str | None


BRANDS = {
    "gpt": Brand("GPT", None, "G", "hyphen", "openai"),
    "o": Brand("o", None, "o", "attach", "openai"),
    "codex": Brand("Codex", None, "Cx", "space", "openai"),
    "chatgpt": Brand("ChatGPT", "CGPT", "CG", "hyphen", "openai"),
    "gemini": Brand("Gemini", "Gem", "Gm", "space", "google"),
    "gemma": Brand("Gemma", None, "Gma", "space", "google"),
    "deepseek": Brand("DeepSeek", "DS", "DS", "space", "deepseek"),
    "qwen": Brand("Qwen", None, "Q", "attach", "qwen"),
    "qwq": Brand("QwQ", None, "QwQ", "attach", "qwen"),
    "qvq": Brand("QVQ", None, "QVQ", "attach", "qwen"),
    "kimi": Brand("Kimi", None, "K", "space", "moonshot"),
    "moonshot": Brand("Moonshot", "MS", "MS", "space", "moonshot"),
    "glm": Brand("GLM", None, "GLM", "hyphen", "zhipu"),
    "chatglm": Brand("ChatGLM", "CGLM", "CGLM", "attach", "zhipu"),
    "codegeex": Brand("CodeGeeX", "CGX", "CGX", "attach", "zhipu"),
    "minimax": Brand("MiniMax", "MM", "MM", "space", "minimax"),
    "abab": Brand("abab", None, "ab", "attach", "minimax"),
    "doubao": Brand("Doubao", "DB", "DB", "space", "bytedance"),
    "seed": Brand("Seed", None, "Sd", "space", "bytedance"),
    "ernie": Brand("ERNIE", None, "E", "space", "baidu"),
    "hunyuan": Brand("Hunyuan", "HY", "HY", "space", "tencent"),
    "step": Brand("Step", None, "St", "hyphen", "stepfun"),
    "yi": Brand("Yi", None, "Yi", "space", "01ai"),
    "baichuan": Brand("Baichuan", "BC", "BC", "attach", "baichuan"),
    "internlm": Brand("InternLM", "ILM", "ILM", "attach", "shlab"),
    "llama": Brand("Llama", None, "L", "space", "meta"),
    "codellama": Brand("CodeLlama", "CLlama", "CL", "space", "meta"),
    "mistral": Brand("Mistral", "Mis", "Mi", "space", "mistral"),
    "mixtral": Brand("Mixtral", "Mix", "Mx", "space", "mistral"),
    "codestral": Brand("Codestral", "Cdstrl", "Cs", "space", "mistral"),
    "devstral": Brand("Devstral", "Dvstrl", "Dv", "space", "mistral"),
    "magistral": Brand("Magistral", "Mgstrl", "Mg", "space", "mistral"),
    "phi": Brand("Phi", None, "Phi", "hyphen", "microsoft"),
    "grok": Brand("Grok", None, "Gk", "space", "xai"),
    "command": Brand("Command", "Cmd", "Cmd", "space", "cohere"),
    "granite": Brand("Granite", "Gran", "Gr", "space", "ibm"),
}
CLAUDE_FAMILIES = {"opus", "sonnet", "haiku", "fable", "mythos", "instant"}

WORDS = {"vl": "VL", "tts": "TTS", "asr": "ASR", "ocr": "OCR", "oss": "OSS", "ui": "UI", "r1": "R1", "rl": "RL",
         "moe": "MoE", "omni": "Omni", "4o": "4o"}
DROP = {"instruct", "it", "hf", "chat-hf"}
QUALS = {"abliterated", "uncensored", "heretic", "distill", "distilled", "merged", "ft", "finetune", "exp", "dpo", "sft"}

SIZE = re.compile(r"^(?:\d+(?:\.\d+)?|\d+x\d+(?:\.\d+)?|e\d+(?:\.\d+)?)[bmt]$")
ACTIVE = re.compile(r"^a\d+(?:\.\d+)?b$")
VER = re.compile(r"^v?\d+(?:\.\d+)*[a-z]?$")
LETTER_VER = re.compile(r"^[a-z]\d+(?:\.\d+)*$")


@dataclass
class Parsed:
    brand: str
    abbr: str | None
    btiny: str
    style: str
    ver: str = ""
    words: list = field(default_factory=list)
    sizes: list = field(default_factory=list)
    quals: list = field(default_factory=list)
    provider: str | None = None


def _ver_display(token: str) -> str:
    return token.upper() if token[0] in "vV" or LETTER_VER.match(token) else token


def _word(token: str) -> str:
    if token in WORDS:
        return WORDS[token]
    if LETTER_VER.match(token):
        return token.upper()
    return token[:1].upper() + token[1:]


def parse(model_id: str) -> Parsed:
    toks = [t for t in model_id.split("-") if t]
    if not toks:
        return Parsed("?", None, "?", "space")
    # Claude：claude-opus-5-5 / claude-3-5-sonnet
    if toks[0] == "claude" and len(toks) > 1:
        rest = toks[1:]
        fam, nums, others = None, [], []
        if rest[0] in CLAUDE_FAMILIES:
            fam, rest = rest[0], rest[1:]
            while rest and re.fullmatch(r"\d{1,2}", rest[0]) and len(nums) < 2:
                nums.append(rest.pop(0))
            others = rest
        else:
            while rest and re.fullmatch(r"\d{1,2}", rest[0]) and len(nums) < 2:
                nums.append(rest.pop(0))
            if rest and rest[0] in CLAUDE_FAMILIES:
                fam = rest.pop(0)
            others = rest
        if fam:
            p = Parsed(fam.title(), None, fam[0].upper(), "space", ".".join(nums), provider="anthropic")
            _classify(p, others)
            return p
    head = toks[0]
    m = re.fullmatch(r"([a-z]+?)(\d[\d.]*[a-z]?)?", head)
    key = m.group(1) if m else head
    attached = m.group(2) if m else None
    brand = BRANDS.get(key) if m else None
    rest = toks[1:]
    if brand is None:
        brand = Brand(head[:1].upper() + head[1:], None, head[:1].upper(), "space", None)
        p = Parsed(brand.display, brand.abbr, brand.tiny, brand.style)
    else:
        p = Parsed(brand.display, brand.abbr, brand.tiny, brand.style, provider=brand.provider)
        if attached:
            p.ver = attached
        elif rest and not SIZE.match(rest[0]) and (VER.match(rest[0]) or LETTER_VER.match(rest[0])):
            p.ver = _ver_display(rest.pop(0))
    _classify(p, rest)
    return p


def _classify(p: Parsed, tokens: list) -> None:
    for i, t in enumerate(tokens):
        if t in DROP or ACTIVE.match(t):
            continue
        if SIZE.match(t):
            p.sizes.append(t[:-1] + t[-1].upper())
        elif t in QUALS:
            p.quals.append(_word(t))
        elif i == 0 and not p.ver and (VER.match(t) or LETTER_VER.match(t)):
            p.ver = _ver_display(t)
        else:
            p.words.append(_word(t))


def _brandver(p: Parsed, compact: bool = False) -> str:
    if compact:
        brand = p.abbr or p.brand
        ver = re.sub(r"^V(?=\d)", "", p.ver)
        return brand + ver
    if not p.ver:
        return p.brand
    if p.style == "hyphen":
        return f"{p.brand}-{p.ver}"
    if p.style == "attach" and p.ver[:1].isdigit():
        return p.brand + p.ver
    return f"{p.brand} {p.ver}"


def _join(*parts) -> str:
    return " ".join(x for x in parts if x)


def full_name(p: Parsed) -> str:
    words = list(p.words)
    head = _brandver(p)
    if p.style == "hyphen" and not p.ver and words:  # gpt-oss-120b → GPT-OSS 120B
        head = f"{p.brand}-{words.pop(0)}"
    return _join(head, *words, *p.sizes, *p.quals)


def _initials(words) -> str:
    return "".join(w[:1].upper() for w in words)


def _cut(text: str, limit: int) -> str:
    return text[:limit].rstrip(" -.")


def short_candidates(p: Parsed, full_info: bool) -> list:
    """按偏好排序的 short 候选；full_info=True 时每个候选都带上尺寸和限定词。"""
    extra = p.sizes + p.quals if full_info else []
    extra4 = [x if x in p.sizes else x[:4] for x in extra]
    compact = _brandver(p, compact=True)
    out = [full_name(p) if full_info or not (p.sizes or p.quals) else None,
           _join(_brandver(p), *p.words, *extra),
           _join(compact, *p.words, *extra)]
    if full_info:
        out.append(_join(compact + _initials(p.words), *extra4))
        out.append(_join(compact + _initials(p.words), *[x.rstrip("B") if x in p.sizes else x[:1] for x in extra]))
    else:
        for k in range(1, len(p.words)):
            out.append(_join(compact, *p.words[:-k]))
    out.append(_cut(_join(compact, *p.words, *extra), SHORT_MAX))
    return [c for c in out if c]


def tiny_candidates(p: Parsed, full_info: bool) -> list:
    ver = re.sub(r"^V(?=\d)", "", p.ver)
    if ver[:1].isalpha() and p.btiny.endswith(ver[:1]):  # Kimi K2 → K2，MiniMax M2 → MM2
        ver = ver[1:]
    base = p.btiny + ver
    words = _initials(p.words)
    extra = "".join([s.rstrip("BMT") for s in p.sizes] + [q[:1] for q in p.quals]) if full_info else ""
    out = []
    for k in range(len(words), -1, -1):
        out.append(base + words[:k] + extra)
        out.append((base + words[:k] + extra).replace(".", ""))
    out.append(_cut((base + words + extra).replace(".", ""), TINY_MAX))
    return out


def _first_fit(cands, limit) -> str:
    for c in cands:
        if len(c) <= limit:
            return c
    return _cut(cands[-1], limit)


# 内置别名表：规则生成得不好看的。键是 clean_id 之后的 id。
ALIASES = {
    "claude-opus-5-5": ("Opus 5.5", "Opus 5.5", "O5.5"),
    "gpt-6.2-astra": ("GPT-6.2 Astra", "GPT6.2 Astra", "G6.2A"),
    "gpt-oss-120b": ("GPT-OSS 120B", "GPT-OSS 120B", "GO120"),
    "gpt-oss-20b": ("GPT-OSS 20B", "GPT-OSS 20B", "GO20"),
    "deepseek-chat": ("DeepSeek Chat", "DS Chat", "DSC"),
    "deepseek-reasoner": ("DeepSeek Reasoner", "DS Reasoner", "DSR"),
    "codex-mini": ("Codex Mini", "Codex Mini", "CxM"),
    "qwen-max": ("Qwen Max", "Qwen Max", "QMax"),
    "qwen-plus": ("Qwen Plus", "Qwen Plus", "QPlus"),
    "qwen-flash": ("Qwen Flash", "Qwen Flash", "QF"),
}


def infer_provider(raw: str, model_id: str | None = None) -> str | None:
    model_id = model_id or clean_id(raw)
    p = parse(model_id)
    if p.provider:
        return p.provider
    parts = (raw or "").lower().split("/")
    for part in parts[:-1][::-1]:
        if part in VENDOR_HINT:
            return VENDOR_HINT[part]
    m = BEDROCK_PREFIX.match((raw or "").lower())
    if m:
        vendor = m.group(0).rstrip(".").split(".")[-1]
        return VENDOR_HINT.get(vendor, vendor)
    return None


def names(model_id: str) -> dict:
    """单个模型的 name / short / tiny（不考虑重名）。"""
    if model_id in ALIASES:
        n, s, t = ALIASES[model_id]
        return {"name": n, "short": s, "tiny": t, "auto": False}
    p = parse(model_id)
    return {"name": full_name(p), "short": _first_fit(short_candidates(p, False), SHORT_MAX),
            "tiny": _first_fit(tiny_candidates(p, False), TINY_MAX), "auto": True}


def _valid_override(value, limit) -> str | None:
    if isinstance(value, str):
        value = value.strip()
        if value and len(value) <= limit:
            return value
    return None


def describe(model_id: str, override: dict | None = None) -> dict:
    """model 行（插件提供）优先，其次别名表，最后规则生成。auto 标记哪些字段可以为去重而改动。"""
    base = names(model_id)
    result = {"name": base["name"], "short": base["short"], "tiny": base["tiny"],
              "autoShort": base["auto"], "autoTiny": base["auto"]}
    if override:
        name = _valid_override(override.get("name"), 40)
        short = _valid_override(override.get("short"), SHORT_MAX)
        tiny = _valid_override(override.get("tiny"), TINY_MAX)
        if name:
            result["name"] = name
            if not short:  # 插件只给了 name：short 从 name 取
                result["short"] = name if len(name) <= SHORT_MAX else result["short"]
        if short:
            result["short"], result["autoShort"] = short, False
        if tiny:
            result["tiny"], result["autoTiny"] = tiny, False
    return result


def dedupe(entries: list) -> None:
    """entries: [{"id", "short", "tiny", "autoShort", "autoTiny"}]，原地修改 short / tiny 让它们各自不重名。"""
    for fieldname, auto_key, limit, cand_fn in (("short", "autoShort", SHORT_MAX, short_candidates),
                                                 ("tiny", "autoTiny", TINY_MAX, tiny_candidates)):
        for _ in range(3):
            groups = {}
            for e in entries:
                groups.setdefault(e[fieldname].lower(), []).append(e)
            clashes = [g for g in groups.values() if len(g) > 1]
            if not clashes:
                break
            taken = {k for k, g in groups.items() if len(g) == 1}
            for group in clashes:
                for e in group:
                    if not e[auto_key] or e["id"] in ALIASES:
                        continue
                    alt = _first_fit(cand_fn(parse(e["id"]), True), limit)
                    if alt.lower() != e[fieldname].lower() and alt.lower() not in taken:
                        e[fieldname] = alt
                        taken.add(alt.lower())
        # 还重名：自动生成的一方加数字
        seen = {}
        for e in entries:
            key = e[fieldname].lower()
            if key not in seen:
                seen[key] = e
                continue
            if not e[auto_key]:
                other = seen[key]
                if other[auto_key]:  # 让自动生成的那个让位
                    seen[key] = e
                    e = other
                else:
                    continue
            used = {x[fieldname].lower() for x in entries}
            for i in range(2, 100):
                cand = _cut(e[fieldname], limit - len(str(i))) + str(i)
                if cand.lower() not in used:
                    e[fieldname] = cand
                    break
