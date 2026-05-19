"""Telegram bot entry point. Wires user commands to the agent."""
from __future__ import annotations

import logging
from decimal import Decimal
from functools import wraps
from typing import Awaitable, Callable, Optional

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (
    Application,
    ApplicationBuilder,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
)
from web3 import Web3

import db
from agent import (
    MintPlan,
    execute_mint,
    get_all_balances,
    get_balance,
    is_connected,
    prepare_mint,
)
from config import (
    CHAINS,
    MINT_RATE_LIMIT_PER_MIN,
    TELEGRAM_ALLOWED_IDS,
    TELEGRAM_BOT_TOKEN,
    WALLET_ADDRESS,
    get_chain,
    list_chains,
)

logging.basicConfig(
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    level=logging.INFO,
)
log = logging.getLogger("nft-bot")


# ---------- helpers ----------

def chain_keyboard() -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton("Ethereum Mainnet", callback_data="chain:eth"),
            InlineKeyboardButton("Sepolia Testnet", callback_data="chain:sep"),
        ],
        [
            InlineKeyboardButton("Arbitrum Mainnet", callback_data="chain:arb"),
            InlineKeyboardButton("Base Mainnet", callback_data="chain:base"),
        ],
    ]
    return InlineKeyboardMarkup(rows)


def whitelist_only(
    handler: Callable[[Update, ContextTypes.DEFAULT_TYPE], Awaitable[None]],
) -> Callable[[Update, ContextTypes.DEFAULT_TYPE], Awaitable[None]]:
    @wraps(handler)
    async def wrapper(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user = update.effective_user
        if not user or user.id not in TELEGRAM_ALLOWED_IDS:
            log.warning("Blocked unauthorized user: %s", user.id if user else "unknown")
            if update.effective_message:
                await update.effective_message.reply_text(
                    "🚫 Akses ditolak. Hubungi admin untuk masuk daftar whitelist."
                )
            return
        await handler(update, context)

    return wrapper


def _get_active_chain(context: ContextTypes.DEFAULT_TYPE):
    key = context.user_data.get("chain_key") if context.user_data else None
    if key:
        try:
            return get_chain(key)
        except ValueError:
            return None
    return None


def _wei_to_eth(wei: int) -> str:
    return f"{(Decimal(wei) / Decimal(10 ** 18)):.6f}"


# ---------- commands ----------

@whitelist_only
async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    text = (
        "👋 Selamat datang di NFT Minting Bot!\n"
        "Sebelum mulai, pilih jaringan yang ingin kamu gunakan:"
    )
    await update.message.reply_text(text, reply_markup=chain_keyboard())


@whitelist_only
async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    text = (
        "*NFT Minting Bot — Daftar Perintah*\n\n"
        "/start — Mulai & pilih jaringan aktif\n"
        "/jaringan `[eth|sep|arb|base]` — Ganti jaringan aktif\n"
        "/saldo `[eth|sep|arb|base]` — Cek saldo (kosongkan untuk semua jaringan)\n"
        "/mint `<contract> [jumlah]` — Mint NFT (default jumlah=1)\n"
        "/ya — Konfirmasi mint\n"
        "/tidak — Batalkan mint\n"
        "/stop — Hentikan proses mint berjalan\n"
        "/status — Riwayat 5 mint terakhir\n"
        "/help — Bantuan ini\n"
    )
    await update.message.reply_markdown(text)


@whitelist_only
async def cmd_jaringan(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not context.args:
        await update.message.reply_text(
            "Pilih jaringan baru:", reply_markup=chain_keyboard()
        )
        return
    try:
        chain = get_chain(context.args[0])
    except ValueError as e:
        await update.message.reply_text(f"❌ {e}")
        return
    context.user_data["chain_key"] = chain.key
    await update.message.reply_text(
        f"✅ Jaringan berhasil diganti ke: {chain.name}"
    )


async def on_chain_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    user = update.effective_user
    if not user or user.id not in TELEGRAM_ALLOWED_IDS:
        await query.edit_message_text("🚫 Akses ditolak.")
        return
    if not query.data or not query.data.startswith("chain:"):
        return
    key = query.data.split(":", 1)[1]
    try:
        chain = get_chain(key)
    except ValueError as e:
        await query.edit_message_text(f"❌ {e}")
        return
    context.user_data["chain_key"] = chain.key
    await query.edit_message_text(
        f"✅ Jaringan aktif: {chain.name}\n"
        f"Semua perintah mint akan berjalan di jaringan ini.\n"
        f"Ketik /help untuk melihat daftar perintah."
    )


@whitelist_only
async def cmd_saldo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if context.args:
        try:
            chain = get_chain(context.args[0])
        except ValueError as e:
            await update.message.reply_text(f"❌ {e}")
            return
        try:
            bal = get_balance(chain)
        except Exception as e:
            await update.message.reply_text(f"❌ Gagal ambil saldo {chain.name}: {e}")
            return
        suffix = " (test)" if chain.is_testnet else ""
        await update.message.reply_text(
            f"💰 Saldo {chain.name}: {bal.ether:.4f} {chain.symbol}{suffix}"
        )
        return

    # All chains
    lines = ["💰 Saldo semua jaringan:"]
    for chain in list_chains():
        if not chain.rpc_url:
            lines.append(f"• {chain.name:<18}: (RPC belum diatur)")
            continue
        try:
            bal = get_balance(chain)
            suffix = " (test)" if chain.is_testnet else ""
            lines.append(
                f"• {chain.name:<18}: {bal.ether:.4f} {chain.symbol}{suffix}"
            )
        except Exception as e:
            lines.append(f"• {chain.name:<18}: error ({e})")
    await update.message.reply_text("\n".join(lines))


@whitelist_only
async def cmd_status(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    rows = db.recent_mints(update.effective_user.id, limit=5)
    if not rows:
        await update.message.reply_text("Belum ada riwayat mint.")
        return
    lines = ["*Riwayat 5 mint terakhir:*"]
    for r in rows:
        chain = CHAINS.get(r["chain_key"])
        chain_name = chain.name if chain else r["chain_key"]
        status_icon = {"success": "✅", "failed": "❌", "pending": "⏳"}.get(
            r["status"], "•"
        )
        tx_part = ""
        if r["tx_hash"] and chain:
            tx_part = f"\n   {chain.explorer_tx}{r['tx_hash']}"
        lines.append(
            f"{status_icon} `{r['contract'][:10]}...` x{r['quantity']} "
            f"on {chain_name}{tx_part}"
        )
    await update.message.reply_markdown("\n".join(lines))


@whitelist_only
async def cmd_mint(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chain = _get_active_chain(context)
    if not chain:
        await update.message.reply_text(
            "Pilih jaringan dulu dengan /start atau /jaringan."
        )
        return

    if not context.args:
        await update.message.reply_text(
            "Cara pakai: /mint <contract_address> [jumlah]"
        )
        return

    contract_address = context.args[0]
    if not Web3.is_address(contract_address):
        await update.message.reply_text("❌ Format contract address tidak valid.")
        return

    try:
        quantity = int(context.args[1]) if len(context.args) > 1 else 1
    except ValueError:
        await update.message.reply_text("❌ Jumlah harus berupa angka.")
        return
    if quantity < 1 or quantity > 50:
        await update.message.reply_text("❌ Jumlah harus antara 1 dan 50.")
        return

    # Rate limit (per user, last 60s).
    used = db.mints_in_window(update.effective_user.id, 60)
    if used + quantity > MINT_RATE_LIMIT_PER_MIN:
        await update.message.reply_text(
            f"⏱ Rate limit: maks {MINT_RATE_LIMIT_PER_MIN} mint/menit "
            f"(kamu sudah {used})."
        )
        return

    await update.message.reply_text("🔍 Mengambil ABI dari Etherscan...")
    try:
        plan = await prepare_mint(chain, contract_address, quantity)
    except Exception as e:
        await update.message.reply_text(f"❌ Gagal menyiapkan mint: {e}")
        return

    # Pre-flight balance check.
    try:
        bal = get_balance(chain)
    except Exception as e:
        await update.message.reply_text(f"❌ Gagal cek saldo: {e}")
        return

    needed = plan.total_value_wei + plan.estimated_fee_wei * plan.quantity
    if bal.wei < needed:
        await update.message.reply_text(
            f"❌ Saldo tidak cukup. Butuh ~{_wei_to_eth(needed)} {chain.symbol}, "
            f"saldo {bal.ether:.6f} {chain.symbol}."
        )
        return

    # Stash the plan and stop flag.
    context.user_data["pending_plan"] = plan
    context.user_data["stop_requested"] = False

    name = plan.contract_name or "(tidak diketahui)"
    await update.message.reply_text(
        f"🔍 Mengambil ABI dari Etherscan...\n"
        f"✅ Kontrak ditemukan: {name}\n"
        f"🔧 Fungsi mint: {plan.mint_signature}\n"
        f"⛓ Jaringan aktif: {chain.name}\n"
        f"⛽ Estimasi gas: {_wei_to_eth(plan.estimated_fee_wei)} {chain.symbol} per tx\n"
        f"💵 Harga mint: {_wei_to_eth(plan.mint_price_wei)} {chain.symbol} per token\n"
        f"💰 Saldo kamu: {bal.ether:.6f} {chain.symbol}\n"
        f"Siap mint {plan.quantity}x NFT. Ketik /ya untuk lanjut atau /tidak untuk batal."
    )


@whitelist_only
async def cmd_ya(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    plan: Optional[MintPlan] = context.user_data.pop("pending_plan", None)
    if not plan:
        await update.message.reply_text("Tidak ada mint yang menunggu konfirmasi.")
        return
    context.user_data["stop_requested"] = False
    user_id = update.effective_user.id

    for i in range(1, plan.quantity + 1):
        if context.user_data.get("stop_requested"):
            await update.message.reply_text(
                f"🛑 Dihentikan oleh user setelah {i - 1}/{plan.quantity}."
            )
            return
        await update.message.reply_text(f"⏳ Mint {i}/{plan.quantity} sedang diproses...")
        result = await execute_mint(plan)
        if result.success:
            db.record_mint(
                user_id=user_id,
                chain_key=plan.chain.key,
                contract=plan.contract_address,
                status="success",
                tx_hash=result.tx_hash,
                quantity=1,
            )
            await update.message.reply_text(
                f"✅ Mint {i}/{plan.quantity} sukses!\n{result.explorer_url}"
            )
        else:
            db.record_mint(
                user_id=user_id,
                chain_key=plan.chain.key,
                contract=plan.contract_address,
                status="failed",
                tx_hash=result.tx_hash,
                error=result.error,
                quantity=1,
            )
            await update.message.reply_text(
                f"❌ Mint {i}/{plan.quantity} gagal: {result.error}"
            )
            return

    await update.message.reply_text(
        f"🎉 Selesai! Total {plan.quantity} NFT berhasil di-mint."
    )


@whitelist_only
async def cmd_tidak(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if context.user_data.pop("pending_plan", None):
        await update.message.reply_text("❎ Mint dibatalkan.")
    else:
        await update.message.reply_text("Tidak ada mint yang menunggu konfirmasi.")


@whitelist_only
async def cmd_stop(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    context.user_data["stop_requested"] = True
    context.user_data.pop("pending_plan", None)
    await update.message.reply_text(
        "🛑 Permintaan stop diterima. Mint akan berhenti setelah tx aktif selesai."
    )


# ---------- error handler ----------

async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    log.exception("Unhandled error", exc_info=context.error)
    if isinstance(update, Update) and update.effective_message:
        await update.effective_message.reply_text(
            f"⚠️ Internal error: {context.error}"
        )


# ---------- main ----------

def build_app() -> Application:
    db.init_db()
    app = ApplicationBuilder().token(TELEGRAM_BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CommandHandler("jaringan", cmd_jaringan))
    app.add_handler(CommandHandler("saldo", cmd_saldo))
    app.add_handler(CommandHandler("mint", cmd_mint))
    app.add_handler(CommandHandler("ya", cmd_ya))
    app.add_handler(CommandHandler("tidak", cmd_tidak))
    app.add_handler(CommandHandler("stop", cmd_stop))
    app.add_handler(CommandHandler("status", cmd_status))
    app.add_handler(CallbackQueryHandler(on_chain_button, pattern=r"^chain:"))
    app.add_error_handler(on_error)
    return app


def main() -> None:
    log.info("Wallet: %s", WALLET_ADDRESS)
    log.info("Whitelisted Telegram IDs: %s", sorted(TELEGRAM_ALLOWED_IDS))
    for chain in list_chains():
        if chain.rpc_url:
            log.info("Connected: %s (%s)", is_connected(chain), chain.name)
    app = build_app()
    log.info("Bot is running. Press Ctrl+C to stop.")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
