"""脱敏与摘要。

留存策略的前提是「正文先脱敏再落库」：邮箱、手机号、身份证号、银行卡号四类
按最常见的形态做掩码，其余内容原样保留。摘要对**脱敏后**文本计算，
字符数也是脱敏后长度 —— 这样摘要与落库正文可以互相校验，且不会因为原文
里有敏感字段而被反推。
"""
from __future__ import annotations

import hashlib
import re

_EMAIL = re.compile(r"([A-Za-z0-9._%+\-])[A-Za-z0-9._%+\-]*(@[A-Za-z0-9.\-]+\.[A-Za-z]{2,})")
_PHONE = re.compile(r"(?<!\d)(1[3-9]\d)\d{4}(\d{4})(?!\d)")
_IDCARD = re.compile(r"(?<!\d)(\d{6})\d{8}(\d{3}[\dXx])(?!\d)")
_BANKCARD = re.compile(r"(?<!\d)(\d{4})\d{8,11}(\d{4})(?!\d)")


def mask(text: str) -> str:
    """四类敏感字段掩码，保留可读轮廓，其余不动。"""
    if not text:
        return text
    out = _EMAIL.sub(lambda m: m.group(1) + "***" + m.group(2), text)
    out = _PHONE.sub(lambda m: m.group(1) + "****" + m.group(2), out)
    out = _IDCARD.sub(lambda m: m.group(1) + "********" + m.group(2), out)
    out = _BANKCARD.sub(lambda m: m.group(1) + "********" + m.group(2), out)
    return out


def sha256_hex(text: str) -> str:
    """64 位小写十六进制摘要；空文本也返回摘要（空串的 SHA-256），保证列非空可校验。"""
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def summarize(text: str) -> dict:
    """对脱敏后文本产出摘要与字符数。"""
    masked = mask(text or "")
    return {"sha256": sha256_hex(masked), "chars": len(masked)}
