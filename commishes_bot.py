import json, os, re, time, urllib.parse, urllib.request, urllib.error
from pathlib import Path

TELEGRAM_TOKEN = os.environ["TELEGRAM_TOKEN"].strip()
CHAT_ID = str(os.environ["CHAT_ID"])
DATA_FILE = Path("auctions.json")


def telegram(method, params=None):
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/{method}"
    data = urllib.parse.urlencode(params or {}).encode() if params is not None else None
    req = urllib.request.Request(url, data=data)
    try:
        with urllib.request.urlopen(req, timeout=30) as response:
            result = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        # Telegram's error description is safe to show; never print the URL/token.
        try:
            details = json.loads(error.read().decode("utf-8"))
            description = details.get("description", "No description")
        except Exception:
            description = str(error.reason)
        token_shape = (
            f"length={len(TELEGRAM_TOKEN)}, "
            f"has_colon={':' in TELEGRAM_TOKEN}, "
            f"prefix_before_colon_is_numeric={TELEGRAM_TOKEN.partition(':')[0].isdigit()}"
        )
        raise RuntimeError(
            f"Telegram HTTP {error.code}: {description}. "
            f"Token format check (value hidden): {token_shape}"
        ) from None
    if not result.get("ok"):
        raise RuntimeError(f"Telegram API error: {result.get('description', 'Unknown error')}")
    return result["result"]


def send_message(message):
    telegram("sendMessage", {"chat_id": CHAT_ID, "text": message})


def load_state():
    if not DATA_FILE.exists():
        return {"auctions": {}, "telegram_offset": None}
    state = json.loads(DATA_FILE.read_text(encoding="utf-8"))
    state.setdefault("auctions", {})
    state.setdefault("telegram_offset", None)
    return state


def save_state():
    temp = DATA_FILE.with_suffix(".tmp")
    temp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(DATA_FILE)


def get_auction_id(url):
    match = re.search(r"/auction/show/([^/?#]+)", url)
    return match.group(1) if match else None


def get_auction_info(url):
    json_url = url.rstrip("/")
    if not json_url.endswith(".json"):
        json_url += ".json"
    request = urllib.request.Request(json_url, headers={
        "User-Agent": "Mozilla/5.0 (compatible; CommishesBidWatcher/1.0)"
    })
    with urllib.request.urlopen(request, timeout=20) as response:
        data = json.loads(response.read().decode("utf-8"))
    payload = data["payload"]
    slot = next(iter(payload["slots"].values()))
    bids = slot.get("bids") or []
    return {
        "title": payload.get("title", "Untitled auction"),
        "bid": slot.get("highestbid"),
        "bids": bids,
        "endsunix": payload.get("endsunix"),
    }


def add_auction(url):
    auction_id = get_auction_id(url)
    if not auction_id:
        raise ValueError("Не удалось определить ID аукциона из ссылки.")
    info = get_auction_info(url)
    if auction_id in state["auctions"]:
        return False, auction_id, info
    state["auctions"][auction_id] = {
        "url": f"https://ych.commishes.com/auction/show/{auction_id}/",
        "title": info["title"],
        "last_bid": info["bid"],
        "last_bids_count": len(info["bids"]),
        "endsunix": info["endsunix"],
    }
    save_state()
    return True, auction_id, info


def check_auctions():
    for auction_id in list(state["auctions"]):
        auction = state["auctions"][auction_id]
        try:
            info = get_auction_info(auction["url"])
            current_bids = info["bids"]
            old_count = int(auction.get("last_bids_count", 0))
            # Commishes отдаёт ставки от новых к старым.
            if len(current_bids) > old_count:
                added_count = len(current_bids) - old_count
                for bid in reversed(current_bids[:added_count]):
                    username = bid.get("name", "Unknown")
                    amount = bid.get("bid", "?")
                    send_message(
                        "🔔 НОВАЯ СТАВКА!\n\n"
                        f"🌸 {info['title']}\n"
                        f"💰 \${amount}\n"
                        f"👤 {username}\n\n{auction['url']}"
                    )
            auction["last_bid"] = info["bid"]
            auction["last_bids_count"] = len(current_bids)
            auction["title"] = info["title"]
            auction["endsunix"] = info["endsunix"]
            end_time = info.get("endsunix")
            if end_time and time.time() >= float(end_time):
                send_message(
                    "🏁 Аукцион завершён!\n\n"
                    f"🌸 {info['title']}\n"
                    f"🆔 {auction_id}\n\nЯ больше не слежу за ним."
                )
                del state["auctions"][auction_id]
                print(f"Removed ended auction {auction_id}")
            else:
                print(f"Checked {auction_id}: {info['title']} — {info['bid']} — {len(current_bids)} bids")
            save_state()
        except Exception as error:
            print(f"⚠️ Ошибка аукциона {auction_id}: {error}")


def handle_message(message):
    if str(message.get("chat", {}).get("id")) != CHAT_ID:
        return
    command = (message.get("text") or "").strip()
    if command == "/start":
        send_message("🌸 Commishes Bid Watcher\n\nКоманды:\n/add <ссылка> — добавить аукцион\n/remove <ID> — удалить\n/list — список аукционов\n/check — проверить сейчас")
    elif command == "/list":
        if not state["auctions"]:
            send_message("📭 Сейчас я ни за одним аукционом не слежу.")
        else:
            lines = ["🌸 Отслеживаемые аукционы:\n"]
            for auction_id, auction in state["auctions"].items():
                lines.append(f"🌸 {auction['title']}\n💰 \${auction.get('last_bid')}\n🆔 {auction_id}\n🔗 {auction['url']}\n")
            send_message("\n".join(lines))
    elif command.startswith("/add"):
        parts = command.split(maxsplit=1)
        if len(parts) != 2:
            send_message("Использование:\n/add ссылка-на-аукцион")
            return
        try:
            added, auction_id, info = add_auction(parts[1].strip())
            if added:
                send_message(
                    "✅ Начал следить!\n\n"
                    f"🌸 {info['title']}\n"
                    f"💰 Текущая ставка: \${info['bid']}\n"
                    f"👥 Ставок: {len(info['bids'])}\n🆔 {auction_id}"
                )
            else:
                send_message(f"ℹ️ Я уже слежу за этим аукционом.\n🆔 {auction_id}")
        except Exception as error:
            send_message(f"❌ Не удалось добавить аукцион.\n\nОшибка: {error}")
    elif command.startswith("/remove"):
        parts = command.split(maxsplit=1)
        if len(parts) != 2:
            send_message("Использование: /remove 65LBI")
            return
        auction_id = parts[1].strip()
        if auction_id in state["auctions"]:
            del state["auctions"][auction_id]
            save_state()
            send_message("🗑 Аукцион удалён из отслеживания.")
        else:
            send_message(f"❌ Аукцион {auction_id} не найден.")
    elif command == "/check":
        send_message("🔎 Проверяю аукционы...")
        check_auctions()
        send_message("✅ Проверка завершена.")


def process_telegram_updates():
    offset = state.get("telegram_offset")
    # Первый запуск: пропускаем старые накопившиеся сообщения.
    if offset is None:
        updates = telegram("getUpdates", {"timeout": 0, "limit": 100})
        if updates:
            state["telegram_offset"] = updates[-1]["update_id"] + 1
            save_state()
        return
    updates = telegram("getUpdates", {"timeout": 0, "offset": offset, "limit": 100})
    for update in updates:
        state["telegram_offset"] = update["update_id"] + 1
        message = update.get("message")
        if message:
            handle_message(message)
    if updates:
        save_state()


state = load_state()

if __name__ == "__main__":
    print(f"🌸 Commishes Bid Watcher — {len(state['auctions'])} auctions")
    process_telegram_updates()
    check_auctions()
    save_state()
