"""Configuration loader. Reads everything from .env via python-dotenv.

Never hardcode secrets here. The real .env file must stay out of git.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Dict, List

from dotenv import load_dotenv

load_dotenv()


def _require(name: str) -> str:
    val = os.getenv(name)
    if not val:
        raise RuntimeError(f"Missing required env var: {name}")
    return val


@dataclass(frozen=True)
class ChainConfig:
    key: str            # short key: eth, sep, arb, base
    name: str           # human-readable name
    rpc_url: str
    chain_id: int
    explorer_tx: str    # base URL for transaction links
    explorer_api: str   # Etherscan-family API base URL
    api_key_env: str    # which env var holds the API key
    symbol: str = "ETH"
    is_testnet: bool = False


# Chain registry. Add more here if you want to support more networks.
CHAINS: Dict[str, ChainConfig] = {
    "eth": ChainConfig(
        key="eth",
        name="Ethereum Mainnet",
        rpc_url=os.getenv("RPC_ETH_MAINNET", ""),
        chain_id=1,
        explorer_tx="https://etherscan.io/tx/",
        explorer_api="https://api.etherscan.io/api",
        api_key_env="ETHERSCAN_API_KEY",
    ),
    "sep": ChainConfig(
        key="sep",
        name="Sepolia Testnet",
        rpc_url=os.getenv("RPC_ETH_SEPOLIA", ""),
        chain_id=11155111,
        explorer_tx="https://sepolia.etherscan.io/tx/",
        explorer_api="https://api-sepolia.etherscan.io/api",
        api_key_env="ETHERSCAN_API_KEY",
        is_testnet=True,
    ),
    "arb": ChainConfig(
        key="arb",
        name="Arbitrum Mainnet",
        rpc_url=os.getenv("RPC_ARB_MAINNET", ""),
        chain_id=42161,
        explorer_tx="https://arbiscan.io/tx/",
        explorer_api="https://api.arbiscan.io/api",
        api_key_env="ARBISCAN_API_KEY",
    ),
    "base": ChainConfig(
        key="base",
        name="Base Mainnet",
        rpc_url=os.getenv("RPC_BASE_MAINNET", ""),
        chain_id=8453,
        explorer_tx="https://basescan.org/tx/",
        explorer_api="https://api.basescan.org/api",
        api_key_env="BASESCAN_API_KEY",
    ),
}


def get_chain(key: str) -> ChainConfig:
    key = (key or "").lower().strip()
    if key not in CHAINS:
        raise ValueError(
            f"Unknown chain '{key}'. Valid: {', '.join(CHAINS.keys())}"
        )
    return CHAINS[key]


def list_chains() -> List[ChainConfig]:
    return list(CHAINS.values())


def get_api_key(chain: ChainConfig) -> str:
    """Return the explorer API key for a chain, falling back to ETHERSCAN_API_KEY.

    Etherscan's v2 unified API key works across most chains, so a single
    ETHERSCAN_API_KEY is acceptable as a fallback.
    """
    return os.getenv(chain.api_key_env) or os.getenv("ETHERSCAN_API_KEY", "")


# Telegram
TELEGRAM_BOT_TOKEN = _require("TELEGRAM_BOT_TOKEN")
_raw_ids = os.getenv("TELEGRAM_ALLOWED_IDS", "").strip()
TELEGRAM_ALLOWED_IDS = {
    int(x.strip()) for x in _raw_ids.split(",") if x.strip().isdigit()
}
if not TELEGRAM_ALLOWED_IDS:
    raise RuntimeError(
        "TELEGRAM_ALLOWED_IDS must contain at least one numeric Telegram user ID."
    )

# Wallet
WALLET_PRIVATE_KEY = _require("WALLET_PRIVATE_KEY")
WALLET_ADDRESS = _require("WALLET_ADDRESS")

# Rate limiting
try:
    MINT_RATE_LIMIT_PER_MIN = int(os.getenv("MINT_RATE_LIMIT_PER_MIN", "10"))
except ValueError:
    MINT_RATE_LIMIT_PER_MIN = 10

# Local SQLite path
DB_PATH = os.getenv("DB_PATH", "mint_history.db")
