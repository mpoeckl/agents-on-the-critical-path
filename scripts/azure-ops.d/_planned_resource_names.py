from __future__ import annotations

import json
import sys

MASK32 = 0xFFFFFFFF
MASK64 = 0xFFFFFFFFFFFFFFFF
BASE32 = "abcdefghijklmnopqrstuvwxyz234567"


def _rotl32(value: int, count: int) -> int:
    value &= MASK32
    return ((value << count) | (value >> (32 - count))) & MASK32


def _unique_string(*parts: str) -> str:
    data = "-".join(parts).encode()
    h2 = h3 = 0
    index = 0
    c1, c2, c3, c4 = 597399067, 2869860233, 1444728091, 197830471
    c6, c7 = 2246822507, 3266489909
    while index + 8 <= len(data):
        h4 = int.from_bytes(data[index : index + 4], "little")
        h5 = int.from_bytes(data[index + 4 : index + 8], "little")
        h4 = _rotl32(h4 * c1, 15) * c2 & MASK32
        h2 = _rotl32(h2 ^ h4, 19)
        h2 = (h2 + h3) & MASK32
        h2 = (h2 * 5 + c3) & MASK32
        h5 = _rotl32(h5 * c2, 17) * c1 & MASK32
        h3 = _rotl32(h3 ^ h5, 13)
        h3 = (h3 + h2) & MASK32
        h3 = (h3 * 5 + c4) & MASK32
        index += 8
    tail = data[index:]
    if tail:
        first = int.from_bytes(tail[:4], "little")
        first = _rotl32(first * c1, 15) * c2 & MASK32
        h2 ^= first
        if len(tail) > 4:
            second = int.from_bytes(tail[4:], "little")
            second = _rotl32(second * c2, 17) * c1 & MASK32
            h3 ^= second
    h2 ^= len(data)
    h3 ^= len(data)
    h2 = (h2 + h3) & MASK32
    h3 = (h3 + h2) & MASK32
    h2 ^= h2 >> 16
    h2 = h2 * c6 & MASK32
    h2 ^= h2 >> 13
    h2 = h2 * c7 & MASK32
    h2 ^= h2 >> 16
    h3 ^= h3 >> 16
    h3 = h3 * c6 & MASK32
    h3 ^= h3 >> 13
    h3 = h3 * c7 & MASK32
    h3 ^= h3 >> 16
    h2 = (h2 + h3) & MASK32
    h3 = (h3 + h2) & MASK32
    hashed = (h3 << 32 | h2) & MASK64
    encoded = []
    for _ in range(13):
        encoded.append(BASE32[(hashed >> 59) & 31])
        hashed = (hashed << 5) & MASK64
    return "".join(encoded)


def _main() -> int:
    platform_group_id, cloud_group_id, platform_generation, cloud_generation = sys.argv[1:5]
    planned = {}
    if platform_generation:
        platform_suffix = _unique_string(platform_group_id, "platform", platform_generation)[:8]
        planned["kv-cp-" + platform_suffix] = "Key Vault"
    if cloud_generation:
        cloud_suffix = _unique_string(cloud_group_id, "cloud", cloud_generation)[:8]
        planned.update(
            {
                "oai-cp-" + cloud_suffix: "Azure AI services",
                "cs-cp-" + cloud_suffix: "Azure AI services",
                "apim-cp-" + cloud_suffix: "API Management",
            }
        )
    try:
        resources = json.load(sys.stdin)
    except ValueError:
        return 2
    if not isinstance(resources, list):
        return 2
    conflicted = False
    for resource in resources:
        if not isinstance(resource, dict) or not isinstance(resource.get("name"), str):
            return 2
        name = resource.get("name", "")
        resource_type = resource.get("type", "unknown")
        lowered = name.casefold()
        unknown = (lowered.startswith("kv-cp-") and not platform_generation) or (
            lowered.startswith(("oai-cp-", "cs-cp-", "apim-cp-")) and not cloud_generation
        )
        state = "conflict" if lowered in planned else "unknown" if unknown else "info"
        if state == "conflict":
            resource_type = planned[name.casefold()]
            conflicted = True
        print(f"{resource_type}\t{name}\t{state}")
    return 3 if conflicted else 0


if __name__ == "__main__":
    sys.exit(_main())
