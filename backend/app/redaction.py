"""Redact credentials before persisting diagnostic payloads."""
import os
import re


def redact(value):
    # Snapshot once per payload, rather than enumerating the environment for
    # every leaf of a large schema or model input. New calls see rotations.
    secrets = [secret for key, secret in os.environ.items() if secret and len(secret) >= 4 and re.search(r"KEY|TOKEN|PASSWORD|SECRET", key, re.I)]
    def clean(item):
        if isinstance(item, dict):
            return {key: "[REDACTED]" if re.fullmatch(r"authorization|api[_-]?key|access[_-]?token|refresh[_-]?token|password|secret|headers", str(key), re.I)
                    else clean(child) for key, child in item.items()}
        if isinstance(item, (list, tuple)):
            return [clean(child) for child in item]
        if not isinstance(item, str):
            return item
        for secret in secrets:
            item = item.replace(secret, "[REDACTED]")
        item = re.sub(r"(?i)(bearer\s+)[\w.\-]+", r"\1[REDACTED]", item)
        item = re.sub(r"(https?://)[^\s/@]+:[^\s/@]+@", r"\1[REDACTED]@", item)
        return re.sub(r"(?i)(api[_-]?key|access[_-]?token|authorization)([\s\"':=]+)[^\s,\"'}]+", r"\1\2[REDACTED]", item)
    return clean(value)
