import json
import os
import shutil
import time
import urllib.request
from html.parser import HTMLParser
from pathlib import Path

PAGE_URL = "https://toyhou.se/43229784.pixel-chibi-raffle/comments"
STATE_FILE = Path(os.environ.get("TOYHOUSE_STATE_FILE", "toyhouse_comments.json"))
SEED_STATE_FILE = Path("toyhouse_comments.json")
TOKEN = os.environ["TELEGRAM_TOKEN"].strip()
CHAT_ID = os.environ["CHAT_ID"].strip()
TOYHOUSE_COOKIE = os.environ.get("TOYHOUSE_COOKIE", "").strip()
CHECK_INTERVAL = max(30, int(os.environ.get("CHECK_INTERVAL", "60")))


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


def telegram(message):
    payload = json.dumps({
        "chat_id": CHAT_ID,
        "text": message,
        "disable_web_page_preview": True
    }).encode()
    request = urllib.request.Request(
        f"https://api.telegram.org/bot{TOKEN}/sendMessage",
        data=payload,
        headers={"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        result = json.loads(response.read().decode("utf-8"))
    if not result.get("ok"):
        raise RuntimeError("Telegram API returned an unsuccessful response")


def fetch_comments():
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Referer": "https://toyhou.se/"
    }
    if TOYHOUSE_COOKIE:
        headers["Cookie"] = TOYHOUSE_COOKIE
    request = urllib.request.Request(PAGE_URL, headers=headers)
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

    if not comments:
        raise RuntimeError("No comments found in the page response; refusing to overwrite watcher state")
    return comments


def load_state():
    if not STATE_FILE.exists():
        if SEED_STATE_FILE.exists() and STATE_FILE != SEED_STATE_FILE:
            STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(SEED_STATE_FILE, STATE_FILE)
        else:
            return None
    return json.loads(STATE_FILE.read_text(encoding="utf-8"))


def save_state(ids):
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(
        json.dumps({"known_ids": ids}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8"
    )


def check_once():
    comments = fetch_comments()
    current_ids = [comment["id"] for comment in comments]
    old_state = load_state()
    if old_state is None:
        save_state(current_ids)
        print(f"Initialized Toyhouse watcher with {len(current_ids)} existing comments.", flush=True)
        return

    known = set(old_state.get("known_ids", []))
    new_comments = [comment for comment in reversed(comments) if comment["id"] not in known]
    for comment in new_comments:
        preview = comment["text"]
        if len(preview) > 700:
            preview = preview[:697] + "..."
        message = (
            "💬 Новый комментарий на Toyhouse!\n\n"
            f"👤 {comment['author']}\n"
            f"{preview or '(пустой комментарий)'}\n\n"
            f"🔗 {comment['url']}\n"
            "🌸 Pixel Chibi Raffle"
        )
        telegram(message)
        print(f"Sent notification for comment {comment['id']} by {comment['author']}", flush=True)

    merged_ids = list(dict.fromkeys(current_ids + old_state.get("known_ids", [])))[:500]
    save_state(merged_ids)
    print(f"Checked Toyhouse page: {len(comments)} comments, {len(new_comments)} new.", flush=True)


def main():
    print(f"Toyhouse watcher started. Checking every {CHECK_INTERVAL} seconds.", flush=True)
    while True:
        started = time.monotonic()
        try:
            check_once()
        except Exception as error:
            print(f"Toyhouse check failed: {type(error).__name__}: {error}", flush=True)
        elapsed = time.monotonic() - started
        time.sleep(max(1, CHECK_INTERVAL - elapsed))


if __name__ == "__main__":
    main()
