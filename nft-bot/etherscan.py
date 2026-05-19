"""Fetch contract ABI and metadata from Etherscan-family explorers."""
from __future__ import annotations

import json
from typing import Any, Dict, List, Optional, Tuple

import aiohttp

from config import ChainConfig, get_api_key


class EtherscanError(RuntimeError):
    pass


async def _get(url: str, params: Dict[str, str]) -> Dict[str, Any]:
    timeout = aiohttp.ClientTimeout(total=20)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.get(url, params=params) as resp:
            resp.raise_for_status()
            return await resp.json()


async def fetch_abi(chain: ChainConfig, contract_address: str) -> List[Dict[str, Any]]:
    """Return parsed ABI list for a verified contract on the given chain."""
    api_key = get_api_key(chain)
    if not api_key:
        raise EtherscanError(
            f"No API key for {chain.name}. Set ETHERSCAN_API_KEY in .env."
        )

    params = {
        "module": "contract",
        "action": "getabi",
        "address": contract_address,
        "apikey": api_key,
    }
    data = await _get(chain.explorer_api, params)

    # Etherscan returns status="1" on success, "0" on error.
    if str(data.get("status")) != "1":
        msg = data.get("result") or data.get("message") or "Unknown error"
        raise EtherscanError(f"Failed to fetch ABI: {msg}")

    try:
        return json.loads(data["result"])
    except (TypeError, json.JSONDecodeError) as e:
        raise EtherscanError(f"Invalid ABI JSON: {e}") from e


async def fetch_source_info(
    chain: ChainConfig, contract_address: str
) -> Optional[Dict[str, Any]]:
    """Return contract source info (ContractName, etc). None if unverified."""
    api_key = get_api_key(chain)
    if not api_key:
        return None

    params = {
        "module": "contract",
        "action": "getsourcecode",
        "address": contract_address,
        "apikey": api_key,
    }
    data = await _get(chain.explorer_api, params)
    result = data.get("result")
    if not isinstance(result, list) or not result:
        return None
    info = result[0]
    if not info.get("ContractName"):
        return None
    return info


# Common mint function name candidates, ordered by preference.
MINT_CANDIDATES: Tuple[str, ...] = (
    "publicMint",
    "mintPublic",
    "mint",
    "claim",
    "freeMint",
    "mintNFT",
    "purchase",
)


def detect_mint_function(abi: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Find a callable mint-like function in the ABI.

    Strategy:
      1. Match by preferred name list above.
      2. Prefer functions taking 0 or 1 uint argument (the quantity).
      3. Prefer payable + nonpayable over view/pure.
    """
    callables = [
        f for f in abi
        if f.get("type") == "function"
        and f.get("stateMutability") in ("payable", "nonpayable")
    ]

    # Index by name (lowercased) for case-insensitive lookup.
    by_name: Dict[str, List[Dict[str, Any]]] = {}
    for f in callables:
        by_name.setdefault(f["name"].lower(), []).append(f)

    def _score(fn: Dict[str, Any]) -> Tuple[int, int]:
        inputs = fn.get("inputs", [])
        # Prefer 1-arg uint, then 0-arg, then more args.
        if len(inputs) == 1 and inputs[0].get("type", "").startswith("uint"):
            arg_score = 0
        elif len(inputs) == 0:
            arg_score = 1
        else:
            arg_score = 2 + len(inputs)
        # Prefer payable last (often requires msg.value); but keep both.
        mut_score = 0 if fn.get("stateMutability") == "nonpayable" else 1
        return (arg_score, mut_score)

    for candidate in MINT_CANDIDATES:
        matches = by_name.get(candidate.lower())
        if matches:
            return sorted(matches, key=_score)[0]

    # Fallback: any function whose name contains "mint" or "claim".
    fuzzy = [
        f for f in callables
        if "mint" in f["name"].lower() or "claim" in f["name"].lower()
    ]
    if fuzzy:
        return sorted(fuzzy, key=_score)[0]

    return None
