import json
import os
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from pathlib import Path

DEFAULT_PAGE_URL = "https://toyhou.se/43229784.pixel-chibi-raffle/comments"
STATE_FILE = Path("toyhouse_comments.json")
TOKEN = os.environ["TELEGRAM_TOKEN"].strip()
CHAT_ID = os.environ["CHAT_ID"].strip()
TOYHOUSE_COOKIE = os.environ.get("TOYHOUSE_COOKIE", "").strip()


class Node:
    def __init__(self, tag="", attrs=None):
        self.tag = tag
        self.attrs = dict(attrs or [])
        self.children = []

    def text(self):
        return "".join(child.text() if isinstance(child, Node) else child for child in self.children)

    def find_all(self, predicate):
        found = []
        for child in self.children:
            if isinstance(child, Node):
                if predicate(child):
                    found.append(child)
                found.extend(child.find_all(predicate))
        return found


class TreeParser(HTMLParser):
    VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input",
            "link", "meta", "param", "source", "track", "wbr"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = Node("root")
        self.stack = [self.root]

    def handle_starttag(self, tag, attrs):
        node = Node(tag, attrs)
        self.stack[-1].children.append(node)
        if tag not in self.VOID:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        self.stack[-1].children.append(Node(tag, attrs))

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i].tag == tag:
                del self.stack[i:]
                break

    def handle_data(self, data):
        self.stack[-1].children.append(data)


def telegram_request(method, payload=None, params=None):
    url = f"https://api.telegram.org/bot{TOKEN}/{method}"
    data = None
    headers = {}
    if params:
        url += "?" + urllib.parse.urlencode(params)
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers)
    with urllib.request.urlopen(request, timeout=30) as response:
        result = json.loads(response.read().decode("utf-8"))
    if not result.get("ok"):
        raise RuntimeError(f"Telegram API error during {method}")
    return result["result"]


def telegram(message):
    telegram_request("sendMessage", {
        "chat_id": CHAT_ID,
        "text": message,
        "disable_web_page_preview": True
    })


def normalize_toyhouse_url(raw_url):
    parsed = urllib.parse.urlsplit(raw_url.strip())
    if parsed.scheme not in ("http", "https") or parsed.hostname not in ("toyhou.se", "www.toyhou.se"):
        raise ValueError("Нужна ссылка именно на пост Toyhouse (toyhou.se).")
    path = parsed.path.rstrip("/")
    if not path or path == "/":
        raise ValueError("Это не похоже на ссылку на пост Toyhouse.")
    if not path.endswith("/comments"):
        path += "/comments"
    return urllib.parse.urlunsplit(("https", "toyhou.se", path, "", ""))


def title_from_url(url):
    slug = url.rstrip("/").split("/")[-2] if url.endswith("/comments") else url.rstrip("/").split("/")[-1]
    return slug.replace("-", " ").replace(".", " ").strip() or "Toyhouse post"


def fetch_comments(page_url):
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Referer": "https://toyhou.se/"
    }
    if TOYHOUSE_COOKIE:
        headers["Cookie"] = TOYHOUSE_COOKIE
    request = urllib.request.Request(page_url, headers=headers)
    with urllib.request.urlopen(request, timeout=30) as response:
        page = response.read().decode("utf-8", errors="replace")

    parser = TreeParser()
    parser.feed(page)
    blocks = parser.root.find_all(
        lambda node: node.tag == "div"
        and {"comment", "forum-post"}.issubset(set(node.attrs.get("class", "").split()))
    )

    comments = []
    for block in blocks:
        anchors = block.find_all(
            lambda node: node.tag == "a" and node.attrs.get("id", "").startswith("comment-")
        )
        if not anchors:
            continue
        comment_id = anchors[0].attrs["id"].removeprefix("comment-")
        author_nodes = block.find_all(
            lambda node: node.tag == "a" and "user-name-badge" in node.attrs.get("class", "").split()
        )
        body_nodes = block.find_all(
            lambda node: node.tag == "div" and any(
                part.startswith("comment-body-") for part in node.attrs.get("class", "").split()
            )
        )
        time_nodes = block.find_all(
            lambda node: node.tag == "abbr" and "datetime" in node.attrs.get("class", "").split()
        )
        author = author_nodes[0].text().strip() if author_nodes else "Unknown"
        body = body_nodes[0].text().strip() if body_nodes else ""
        timestamp = time_nodes[0].attrs.get("title", "") if time_nodes else ""
        comments.append({
            "id": comment_id,
            "author": author,
            "text": body,
            "time": timestamp,
            "url": f"https://toyhou.se/~comments/{comment_id}"
        })
    return comments


def default_state():
    return {
        "update_offset": 0,
        "posts": {
            DEFAULT_PAGE_URL: {
                "title": "Pixel Chibi Raffle",
                "known_ids": [
                    "64951828", "64950428", "64950221", "64949567", "64949285",
                    "64949282", "64949058", "64949040", "64948807", "64948768", "64948711"
                ]
            }
        }
    }


def load_state():
    if not STATE_FILE.exists():
        return default_state()
    old = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    if "posts" in old:
        old.setdefault("update_offset", 0)
        return old
    # Migrate the previous single-page state without losing its known comment IDs.
    return {
        "update_offset": 0,
        "posts": {
            DEFAULT_PAGE_URL: {
                "title": "Pixel Chibi Raffle",
                "known_ids": old.get("known_ids", [])
            }
        }
    }


def save_state(state):
    STATE_FILE.write_text(
        json.dumps(state, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8"
    )


def process_telegram_commands(state):
    updates = telegram_request(
        "getUpdates",
        params={
            "offset": int(state.get("update_offset", 0)) + 1,
            "timeout": 0,
            "allowed_updates": json.dumps(["message"])
        }
    )

    changed = False
    for update in updates:
        state["update_offset"] = update["update_id"]
        message = update.get("message", {})
        chat = message.get("chat", {})
        if str(chat.get("id", "")) != CHAT_ID:
            changed = True
            continue

        text = (message.get("text") or "").strip()
        if not text.startswith("/"):
            changed = True
            continue

        parts = text.split(maxsplit=1)
        command = parts[0].split("@", 1)[0].lower()
        argument = parts[1].strip() if len(parts) > 1 else ""

        if command in ("/start", "/help"):
            telegram(
                "🌸 Toyhouse watcher\n\n"
                "/add ссылка — добавить пост\n"
                "/list — показать отслеживаемые посты\n"
                "/remove номер — убрать пост"
            )
        elif command == "/add":
            if not argument:
                telegram("Пришли ссылку так: /add https://toyhou.se/...")
            else:
                try:
                    url = normalize_toyhouse_url(argument)
                    if url in state["posts"]:
                        telegram("Этот пост уже отслеживается 🌸")
                    else:
                        comments = fetch_comments(url)
                        state["posts"][url] = {
                            "title": title_from_url(url),
                            "known_ids": [comment["id"] for comment in comments]
                        }
                        telegram(
                            "🌸 Добавила пост!\n"
                            f"{url}\n\n"
                            f"Сейчас в нём {len(comments)} комментариев. "
                            "Буду уведомлять о новых."
                        )
                        changed = True
                except Exception as error:
                    telegram(f"Не получилось добавить пост: {error}")
        elif command == "/list":
            if not state["posts"]:
                telegram("Пока нет отслеживаемых постов.")
            else:
                lines = ["🌸 Отслеживаемые посты:"]
                for number, (url, post) in enumerate(state["posts"].items(), start=1):
                    lines.append(f"{number}. {post.get('title', 'Toyhouse post')}\n{url}")
                telegram("\n\n".join(lines))
        elif command == "/remove":
            if not argument.isdigit():
                telegram("Напиши номер поста из /list. Например: /remove 2")
            else:
                number = int(argument)
                urls = list(state["posts"].keys())
                if number < 1 or number > len(urls):
                    telegram("Нет поста с таким номером. Проверь /list.")
                else:
                    removed_url = urls[number - 1]
                    removed = state["posts"].pop(removed_url)
                    telegram(f"Убрала из отслеживания: {removed.get('title', removed_url)}")
                    changed = True
        else:
            telegram("Не знаю такую команду. Напиши /help.")
        changed = True

    if changed:
        save_state(state)
    return state


def check_posts(state):
    for url, post in list(state["posts"].items()):
        comments = fetch_comments(url)
        known = set(post.get("known_ids", []))
        new_comments = [comment for comment in reversed(comments) if comment["id"] not in known]

        for comment in new_comments:
            preview = comment["text"]
            if len(preview) > 700:
                preview = preview[:697] + "..."
            telegram(
                "💬 Новый комментарий на Toyhouse!\n\n"
                f"📌 {post.get('title', 'Toyhouse post')}\n"
                f"👤 {comment['author']}\n"
                f"{preview or '(пустой комментарий)'}\n\n"
                f"🔗 {comment['url']}\n"
                f"🌸 {url}"
            )
            print(f"Sent notification for comment {comment['id']} on {url}", flush=True)

        if comments:
            current_ids = [comment["id"] for comment in comments]
            post["known_ids"] = list(dict.fromkeys(current_ids + post.get("known_ids", [])))[:500]
    save_state(state)
    print(f"Checked {len(state['posts'])} Toyhouse post(s).", flush=True)


def main():
    state = load_state()
    state = process_telegram_commands(state)
    check_posts(state)


if __name__ == "__main__":
    main()
