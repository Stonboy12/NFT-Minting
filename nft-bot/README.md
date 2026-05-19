# NFT Minting Bot (Telegram + web3)

Telegram-controlled NFT minting agent. Supports multi-chain (Ethereum, Sepolia,
Arbitrum, Base), automatic ABI fetching from Etherscan-family explorers, gas
estimation, manual confirmation, SQLite history, whitelist, and rate limiting.

## ⚠️ Security read this first

- **Use a dedicated burner wallet only.** Never put your main wallet's private
  key into the bot. If the wallet running this bot is compromised, you lose
  whatever sits in it.
- The `.env` file is in `.gitignore`. Never commit it. Never paste your private
  key into chats, screenshots, or AI prompts. If a key has ever been exposed,
  rotate it immediately by moving funds to a new wallet.
- Restrict `TELEGRAM_ALLOWED_IDS` to your own Telegram user ID(s).

## Project layout

```
nft-bot/
├── bot.py           # Telegram command handlers
├── agent.py         # web3 mint logic
├── etherscan.py     # ABI auto-fetch + mint fn detection
├── config.py        # .env loader, chain registry
├── db.py            # SQLite mint history
├── .env.example     # template (commit this)
├── .env             # your real secrets (DO NOT commit)
├── .gitignore
└── requirements.txt
```

## Local setup

```bash
cd nft-bot
python3 -m venv venv
source venv/bin/activate          # Windows: venv\Scripts\activate
pip install -r requirements.txt

cp .env.example .env
# Edit .env and fill in your real values
```

### Required `.env` keys

| Key | Notes |
|---|---|
| `TELEGRAM_BOT_TOKEN` | From `@BotFather` on Telegram |
| `TELEGRAM_ALLOWED_IDS` | Comma-separated numeric IDs that may control the bot |
| `WALLET_PRIVATE_KEY` | Burner wallet private key (0x-prefixed) |
| `WALLET_ADDRESS` | The matching public address |
| `ETHERSCAN_API_KEY` | Etherscan v2 unified key works for all chains |
| `RPC_ETH_MAINNET` / `RPC_ETH_SEPOLIA` / `RPC_ARB_MAINNET` / `RPC_BASE_MAINNET` | At least one is required |

### Smoke test the blockchain connection

```bash
python agent.py
# Expected output, e.g.:
# Connected: True  (Ethereum Mainnet)
# Connected: True  (Sepolia Testnet)
# Connected: True  (Arbitrum Mainnet)
# Connected: True  (Base Mainnet)
```

### Run the bot

```bash
python bot.py
```

Open Telegram and chat your bot. Type `/start` to pick a network.

## Commands

| Command | Description |
|---|---|
| `/start` | Welcome + inline keyboard to pick the active chain |
| `/jaringan [eth\|sep\|arb\|base]` | Switch active chain (no arg shows the keyboard) |
| `/saldo [eth\|sep\|arb\|base]` | Wallet balance on one chain or all chains |
| `/mint <contract> [qty]` | Prepare a mint (default qty=1, max 50) |
| `/ya` | Confirm and execute the prepared mint |
| `/tidak` | Cancel the prepared mint |
| `/stop` | Stop a running mint loop after the current tx |
| `/status` | Last 5 mints in your history |
| `/help` | Show this list |

The mint flow:

1. `/mint 0xCONTRACT 3` → bot fetches ABI, detects the mint function, estimates
   gas, checks balance, replies with a summary.
2. `/ya` → bot sends each tx, waits for the receipt, posts the explorer link.
   Use `/stop` mid-loop to bail out after the current tx.
3. Each result (success/failure) is recorded in `mint_history.db`.

## Deploy on a VPS (Ubuntu/Debian)

```bash
# As root or with sudo
apt update && apt install -y python3 python3-venv python3-pip git

# Get the code
git clone https://github.com/Stonboy12/NFT-Minting.git
cd NFT-Minting/nft-bot

# Python deps
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt

# Configure secrets
cp .env.example .env
nano .env       # fill in your values
chmod 600 .env  # restrict permissions
```

Run the bot under `systemd` so it auto-restarts:

```bash
sudo tee /etc/systemd/system/nft-bot.service >/dev/null <<'UNIT'
[Unit]
Description=NFT Minting Telegram Bot
After=network-online.target

[Service]
Type=simple
WorkingDirectory=/root/NFT-Minting/nft-bot
ExecStart=/root/NFT-Minting/nft-bot/venv/bin/python bot.py
Restart=on-failure
RestartSec=5
EnvironmentFile=/root/NFT-Minting/nft-bot/.env

[Install]
WantedBy=multi-user.target
UNIT

sudo systemctl daemon-reload
sudo systemctl enable --now nft-bot
sudo systemctl status nft-bot
sudo journalctl -u nft-bot -f          # follow logs
```

## Notes & limitations

- The mint function detector handles common patterns (`mint`, `publicMint`,
  `claim`, `freeMint`, ...) and tries `mintPrice` / `price` / `cost` getters
  for payable mints. Contracts with allowlist proofs, signatures, or unusual
  argument layouts will need a custom adapter in `agent.py:_build_args`.
- Gas pricing uses `eth.gas_price` (legacy). For EIP-1559-only chains you may
  want to switch to `maxFeePerGas` / `maxPriorityFeePerGas`.
- The bot waits for each tx receipt sequentially. Parallel minting requires
  nonce management beyond this template.
