"""On-chain mint logic. Wraps web3.py and exposes async-friendly helpers."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Dict, List, Optional, Tuple

from eth_account import Account
from web3 import Web3
from web3.exceptions import ContractLogicError
from web3.middleware import geth_poa_middleware

from config import (
    ChainConfig,
    WALLET_ADDRESS,
    WALLET_PRIVATE_KEY,
    get_chain,
    list_chains,
)
from etherscan import detect_mint_function, fetch_abi, fetch_source_info


# ---------- web3 connections ----------

_w3_cache: Dict[str, Web3] = {}


def get_w3(chain: ChainConfig) -> Web3:
    """Return a cached Web3 instance for `chain`."""
    if chain.key in _w3_cache:
        return _w3_cache[chain.key]
    if not chain.rpc_url:
        raise RuntimeError(f"No RPC URL configured for {chain.name}")
    w3 = Web3(Web3.HTTPProvider(chain.rpc_url, request_kwargs={"timeout": 20}))
    # Some L2/POA chains need this middleware.
    w3.middleware_onion.inject(geth_poa_middleware, layer=0)
    _w3_cache[chain.key] = w3
    return w3


def is_connected(chain: ChainConfig) -> bool:
    try:
        return get_w3(chain).is_connected()
    except Exception:
        return False


# ---------- balance ----------

@dataclass
class Balance:
    chain: ChainConfig
    wei: int

    @property
    def ether(self) -> Decimal:
        return Decimal(self.wei) / Decimal(10 ** 18)


def get_balance(chain: ChainConfig, address: Optional[str] = None) -> Balance:
    w3 = get_w3(chain)
    addr = Web3.to_checksum_address(address or WALLET_ADDRESS)
    return Balance(chain=chain, wei=w3.eth.get_balance(addr))


def get_all_balances() -> List[Balance]:
    out: List[Balance] = []
    for chain in list_chains():
        if not chain.rpc_url:
            continue
        try:
            out.append(get_balance(chain))
        except Exception:
            # Skip chains we can't reach right now.
            continue
    return out


# ---------- mint preparation ----------

@dataclass
class MintPlan:
    chain: ChainConfig
    contract_address: str
    contract_name: Optional[str]
    abi: List[Dict[str, Any]]
    mint_fn: Dict[str, Any]
    quantity: int
    mint_price_wei: int       # per-token price
    estimated_gas: int
    gas_price_wei: int
    estimated_fee_wei: int    # gas * gasPrice (per call)
    total_value_wei: int      # quantity * mint_price_wei (msg.value to send)

    @property
    def mint_signature(self) -> str:
        inputs = ",".join(i.get("type", "") for i in self.mint_fn.get("inputs", []))
        return f"{self.mint_fn['name']}({inputs})"


def _read_price(contract: Any) -> int:
    """Try common public price getters. Returns 0 if none found."""
    for getter in ("mintPrice", "price", "cost", "PRICE", "MINT_PRICE"):
        try:
            fn = getattr(contract.functions, getter, None)
            if fn is None:
                continue
            value = fn().call()
            if isinstance(value, int) and value > 0:
                return value
        except (ContractLogicError, ValueError, AttributeError):
            continue
        except Exception:
            continue
    return 0


def _build_args(mint_fn: Dict[str, Any], quantity: int, recipient: str) -> List[Any]:
    """Best-effort argument builder based on the mint function's input types."""
    args: List[Any] = []
    for inp in mint_fn.get("inputs", []):
        t = inp.get("type", "")
        name = (inp.get("name") or "").lower()
        if t.startswith("uint"):
            args.append(quantity)
        elif t == "address":
            args.append(Web3.to_checksum_address(recipient))
        elif t == "bytes32[]" or t == "bytes[]":
            args.append([])  # empty proof for allowlist-style
        elif t == "bool":
            args.append(False)
        else:
            # We can't safely guess complex types.
            raise RuntimeError(
                f"Mint function expects unsupported argument '{name}' of type '{t}'. "
                f"Manual ABI handling required."
            )
    return args


async def prepare_mint(
    chain: ChainConfig, contract_address: str, quantity: int
) -> MintPlan:
    """Fetch ABI, detect mint function, estimate gas. Sync-heavy work runs in a thread."""
    contract_address = Web3.to_checksum_address(contract_address)
    abi = await fetch_abi(chain, contract_address)
    mint_fn = detect_mint_function(abi)
    if mint_fn is None:
        raise RuntimeError("No mint-like function found in this contract's ABI.")
    info = await fetch_source_info(chain, contract_address)
    contract_name = info.get("ContractName") if info else None

    return await asyncio.to_thread(
        _prepare_mint_sync, chain, contract_address, abi, mint_fn, quantity, contract_name
    )


def _prepare_mint_sync(
    chain: ChainConfig,
    contract_address: str,
    abi: List[Dict[str, Any]],
    mint_fn: Dict[str, Any],
    quantity: int,
    contract_name: Optional[str],
) -> MintPlan:
    w3 = get_w3(chain)
    contract = w3.eth.contract(address=contract_address, abi=abi)

    is_payable = mint_fn.get("stateMutability") == "payable"
    price = _read_price(contract) if is_payable else 0
    total_value = price * quantity

    args = _build_args(mint_fn, quantity, WALLET_ADDRESS)
    sender = Web3.to_checksum_address(WALLET_ADDRESS)

    fn_call = contract.functions[mint_fn["name"]](*args)
    try:
        gas = fn_call.estimate_gas({"from": sender, "value": total_value})
    except Exception as e:
        raise RuntimeError(
            f"Gas estimation failed (likely the mint will revert): {e}"
        ) from e

    gas_price = w3.eth.gas_price
    fee = gas * gas_price

    return MintPlan(
        chain=chain,
        contract_address=contract_address,
        contract_name=contract_name,
        abi=abi,
        mint_fn=mint_fn,
        quantity=quantity,
        mint_price_wei=price,
        estimated_gas=gas,
        gas_price_wei=gas_price,
        estimated_fee_wei=fee,
        total_value_wei=total_value,
    )


# ---------- mint execution ----------

@dataclass
class MintResult:
    success: bool
    tx_hash: Optional[str] = None
    error: Optional[str] = None
    explorer_url: Optional[str] = None


async def execute_mint(plan: MintPlan) -> MintResult:
    """Send a single mint transaction and wait for receipt. Runs in a thread."""
    return await asyncio.to_thread(_execute_mint_sync, plan)


def _execute_mint_sync(plan: MintPlan) -> MintResult:
    w3 = get_w3(plan.chain)
    sender = Web3.to_checksum_address(WALLET_ADDRESS)
    try:
        contract = w3.eth.contract(address=plan.contract_address, abi=plan.abi)
        args = _build_args(plan.mint_fn, plan.quantity, WALLET_ADDRESS)
        nonce = w3.eth.get_transaction_count(sender)

        tx = contract.functions[plan.mint_fn["name"]](*args).build_transaction({
            "from": sender,
            "nonce": nonce,
            "value": plan.total_value_wei,
            "gas": int(plan.estimated_gas * 1.2),  # 20% buffer
            "gasPrice": plan.gas_price_wei,
            "chainId": plan.chain.chain_id,
        })

        signed = Account.sign_transaction(tx, WALLET_PRIVATE_KEY)
        tx_hash = w3.eth.send_raw_transaction(signed.rawTransaction)
        tx_hex = tx_hash.hex()
        receipt = w3.eth.wait_for_transaction_receipt(tx_hash, timeout=180)

        url = plan.chain.explorer_tx + tx_hex
        if receipt.status == 1:
            return MintResult(success=True, tx_hash=tx_hex, explorer_url=url)
        return MintResult(
            success=False,
            tx_hash=tx_hex,
            explorer_url=url,
            error="Transaction reverted on-chain.",
        )
    except Exception as e:
        return MintResult(success=False, error=str(e))


# ---------- self-test ----------

def selftest() -> None:
    """Quick connectivity check for every configured chain. Run: python -m agent"""
    for chain in list_chains():
        if not chain.rpc_url:
            print(f"[skip] {chain.name}: no RPC URL")
            continue
        try:
            ok = is_connected(chain)
            print(f"Connected: {ok}  ({chain.name})")
        except Exception as e:
            print(f"Connected: False ({chain.name}) - {e}")


if __name__ == "__main__":
    selftest()
