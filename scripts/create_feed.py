import re
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from pathlib import Path
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup


# ============================================================
# 設定
# ============================================================

SOURCE_URL = "https://www.cresco.co.jp/ja/news.html"
OUTPUT_FILE = Path("docs/cresco-news.xml")

FEED_TITLE = "CRESCO LTD. News (Unofficial RSS Feed)"
FEED_DESCRIPTION = (
    "This is an unofficial RSS feed generated from publicly available "
    "news on the CRESCO LTD. website. It is not affiliated with or "
    "endorsed by CRESCO LTD."
)

# RSSへ出力する最大件数
MAX_FEED_ITEMS = 100

# 日本標準時
JST = timezone(timedelta(hours=9))

REQUEST_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0 Safari/537.36 "
        "CrescoNewsRSS/1.0"
    )
}


# ============================================================
# 日付・カテゴリ
# ============================================================

DATE_PATTERNS = [
    # 2026年11月13日
    re.compile(
        r"(20\d{2})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日"
    ),

    # 2026/11/13、2026.11.13、2026-11-13
    re.compile(
        r"(20\d{2})\s*[./-]\s*(\d{1,2})\s*[./-]\s*(\d{1,2})"
    ),
]

# ページ上で使用されるカテゴリ名。
# 新しいカテゴリがあれば、この一覧へ追加してください。
CATEGORY_NAMES = {
    "トピック",
    "IR情報",
    "企業情報",
    "会社情報",
    "全社情報",
    "経営情報",
    "サービス情報",
    "製品情報",
    "技術情報",
    "採用情報",
    "お知らせ",
    "プレスリリース",
    "イベント",
    "セミナー",
    "イベント・セミナー",
    "サステナビリティ",
}


# ============================================================
# 共通処理
# ============================================================

def clean_text(value):
    """改行や連続した空白を整理する。"""
    if value is None:
        return ""

    return " ".join(str(value).split())


def extract_date(value):
    """文字列から日付を取得する。"""
    text = clean_text(value)

    for pattern in DATE_PATTERNS:
        match = pattern.search(text)

        if not match:
            continue

        try:
            year, month, day = map(int, match.groups())

            return datetime(
                year,
                month,
                day,
                tzinfo=JST,
            )
        except ValueError:
            continue

    return None


def remove_date(value):
    """文字列から日付を取り除く。"""
    result = clean_text(value)

    for pattern in DATE_PATTERNS:
        result = pattern.sub(" ", result)

    return clean_text(result)


def normalize_article_url(href):
    """
    URLを絶対URLへ変換する。

    CRESCOのニュース記事URLの場合は正規化したURLを返し、
    対象外の場合はNoneを返す。
    """
    if not href:
        return None

    absolute_url = urljoin(SOURCE_URL, href)
    parsed = urlparse(absolute_url)

    if parsed.scheme not in {"http", "https"}:
        return None

    if parsed.netloc not in {
        "www.cresco.co.jp",
        "cresco.co.jp",
    }:
        return None

    # ニュース個別ページだけを対象にする
    if not parsed.path.startswith("/ja/news/"):
        return None

    if not parsed.path.endswith(".html"):
        return None

    # クエリ文字列とページ内リンクを除去
    return parsed._replace(
        query="",
        fragment="",
    ).geturl()


# ============================================================
# ニュース1件分のHTML要素を探す
# ============================================================

def get_article_urls(element):
    """指定要素内のニュース記事URLを取得する。"""
    urls = set()

    if element is None:
        return urls

    # 要素自身がリンクの場合
    if getattr(element, "name", None) == "a":
        url = normalize_article_url(element.get("href"))

        if url:
            urls.add(url)

    # 子要素に含まれるリンク
    if hasattr(element, "select"):
        for link in element.select("a[href]"):
            url = normalize_article_url(link.get("href"))

            if url:
                urls.add(url)

    return urls


def element_contains_category(element):
    """HTML要素に既知のカテゴリが含まれているか確認する。"""
    if element is None:
        return False

    values = [
        clean_text(element.get_text(" ", strip=True)),
    ]

    # カテゴリが画像のalt属性などに入っている場合にも対応
    for child in [element, *element.find_all(True)]:
        for attribute in [
            "alt",
            "title",
            "aria-label",
            "data-category",
            "data-type",
        ]:
            value = child.get(attribute)

            if value:
                values.append(clean_text(value))

    combined_text = " ".join(values)

    return any(
        category in combined_text
        for category in CATEGORY_NAMES
    )


def find_article_container(link):
    """
    ニュース1件分の親要素を探す。

    日付と記事URLを含む要素を候補にし、
    その中でもカテゴリを含む親要素を優先する。
    """
    target = link
    best_candidate = None

    for _ in range(15):
        if target is None:
            break

        urls = get_article_urls(target)
        text = clean_text(
            target.get_text(" ", strip=True)
        )

        # 複数ニュースを含むところまで上がったら終了
        if len(urls) > 1:
            break

        if len(urls) == 1 and extract_date(text):
            best_candidate = target

            # カテゴリも含まれていれば、この要素を採用
            if element_contains_category(target):
                return target

        target = target.parent

    # カテゴリが見つからなくても、
    # 日付とURLを含む最適な候補を返す
    if best_candidate is not None:
        return best_candidate

    return link.parent


# ============================================================
# タイトル取得
# ============================================================

def clean_title(value):
    """日付・カテゴリ・NEW表記をタイトルから除去する。"""
    title = remove_date(value)

    for category in sorted(
        CATEGORY_NAMES,
        key=len,
        reverse=True,
    ):
        title = title.replace(category, " ")

    title = re.sub(
        r"\bNEW\b",
        " ",
        title,
        flags=re.IGNORECASE,
    )

    return clean_text(title)


def find_title(link, container):
    """ニュースタイトルを取得する。"""
    generic_labels = {
        "詳細",
        "詳しく見る",
        "詳細を見る",
        "もっと見る",
        "read more",
    }

    # 最初にリンク自体の文字列を使用する
    title = clean_title(
        link.get_text(" ", strip=True)
    )

    if (
        title
        and title.lower()
        not in {label.lower() for label in generic_labels}
    ):
        return title

    # リンクが「詳細を見る」などの場合は見出しを探す
    if container is not None:
        selectors = [
            ".news-title",
            ".title",
            ".ttl",
            "h1",
            "h2",
            "h3",
            "h4",
            "h5",
        ]

        for selector in selectors:
            element = container.select_one(selector)

            if element is None:
                continue

            title = clean_title(
                element.get_text(" ", strip=True)
            )

            if (
                title
                and title.lower()
                not in {
                    label.lower()
                    for label in generic_labels
                }
            ):
                return title

    # 最後にコンテナ全体から取得を試みる
    if container is not None:
        title = clean_title(
            container.get_text(" ", strip=True)
        )

        if title:
            return title

    return ""


# ============================================================
# 掲載日取得
# ============================================================

def find_published_date(link, container):
    """ニュースの掲載日を取得する。"""
    if container is not None:
        published_at = extract_date(
            container.get_text(" ", strip=True)
        )

        if published_at:
            return published_at

    # 見つからなければ、リンクから親方向へ探す
    target = link

    for _ in range(12):
        if target is None:
            break

        published_at = extract_date(
            target.get_text(" ", strip=True)
        )

        if published_at:
            return published_at

        target = target.parent

    return None


# ============================================================
# カテゴリ取得
# ============================================================

def find_categories(container):
    """ニュース1件分の領域からカテゴリを取得する。"""
    if container is None:
        return []

    categories = []
    search_values = []

    # コンテナ全体の表示テキスト
    search_values.append(
        clean_text(
            container.get_text(" ", strip=True)
        )
    )

    # 個々のテキストノード
    for text_node in container.find_all(string=True):
        value = clean_text(text_node)

        if value:
            search_values.append(value)

    # 画像のaltやdata属性なども確認する
    for element in [container, *container.find_all(True)]:
        for attribute in [
            "alt",
            "title",
            "aria-label",
            "data-category",
            "data-type",
        ]:
            value = element.get(attribute)

            if value:
                search_values.append(
                    clean_text(value)
                )

    # 全検索対象からカテゴリ名を探す
    for category in sorted(CATEGORY_NAMES):
        if any(
            category in value
            for value in search_values
        ):
            categories.append(category)

    return categories


# ============================================================
# ニュース一覧取得
# ============================================================

def get_news():
    """CRESCOニュースページからニュース一覧を取得する。"""
    print(f"取得先: {SOURCE_URL}")

    response = requests.get(
        SOURCE_URL,
        headers=REQUEST_HEADERS,
        timeout=30,
    )

    response.raise_for_status()

    # 文字化け対策
    if (
        response.encoding is None
        or response.encoding.lower() == "iso-8859-1"
    ):
        response.encoding = response.apparent_encoding

    soup = BeautifulSoup(
        response.text,
        "html.parser",
    )

    articles = []
    registered_urls = set()

    for link in soup.select("a[href]"):
        article_url = normalize_article_url(
            link.get("href")
        )

        if not article_url:
            continue

        # 同一URLは1件だけ登録する
        if article_url in registered_urls:
            continue

        container = find_article_container(link)

        title = find_title(
            link,
            container,
        )

        if not title:
            print(
                f"タイトルを取得できないため除外: {article_url}"
            )
            continue

        published_at = find_published_date(
            link,
            container,
        )

        categories = find_categories(container)

        articles.append(
            {
                "title": title,
                "url": article_url,
                "published_at": published_at,
                "categories": categories,
            }
        )

        registered_urls.add(article_url)

    if not articles:
        raise RuntimeError(
            "ニュースを1件も取得できませんでした。"
            "CRESCOサイトのHTML構造が変わった可能性があります。"
        )

    # 日付の新しい順に並べる
    articles.sort(
        key=lambda article: (
            article["published_at"]
            or datetime(1900, 1, 1, tzinfo=JST)
        ),
        reverse=True,
    )

    return articles


# ============================================================
# RSS生成
# ============================================================

def create_rss(articles):
    """取得したニュースからRSS 2.0を生成する。"""
    rss = ET.Element(
        "rss",
        {
            "version": "2.0",
        },
    )

    channel = ET.SubElement(rss, "channel")

    ET.SubElement(
        channel,
        "title",
    ).text = FEED_TITLE

    ET.SubElement(
        channel,
        "link",
    ).text = SOURCE_URL

    ET.SubElement(
        channel,
        "description",
    ).text = FEED_DESCRIPTION

    ET.SubElement(
        channel,
        "language",
    ).text = "ja"

    # 最新記事の日付をフィード更新日として使用
    latest_published_at = next(
        (
            article["published_at"]
            for article in articles
            if article["published_at"] is not None
        ),
        datetime.now(JST),
    )

    ET.SubElement(
        channel,
        "lastBuildDate",
    ).text = format_datetime(
        latest_published_at.astimezone(timezone.utc),
        usegmt=True,
    )

    # 各ニュースをRSS itemとして出力
    for article in articles[:MAX_FEED_ITEMS]:
        item = ET.SubElement(channel, "item")

        ET.SubElement(
            item,
            "title",
        ).text = article["title"]

        ET.SubElement(
            item,
            "link",
        ).text = article["url"]

        ET.SubElement(
            item,
            "guid",
            {
                "isPermaLink": "true",
            },
        ).text = article["url"]

        # カテゴリ
        for category in article["categories"]:
            ET.SubElement(
                item,
                "category",
            ).text = category

        # Power Automateからもカテゴリを確認できるよう、
        # descriptionにもカテゴリを出力
        if article["categories"]:
            category_text = ", ".join(
                article["categories"]
            )

            description = (
                f"Category: {category_text}\n"
                f"{article['title']}"
            )
        else:
            description = article["title"]

        ET.SubElement(
            item,
            "description",
        ).text = description

        # 公開日
        if article["published_at"] is not None:
            published_utc = article[
                "published_at"
            ].astimezone(timezone.utc)

            ET.SubElement(
                item,
                "pubDate",
            ).text = format_datetime(
                published_utc,
                usegmt=True,
            )

    # docsフォルダーが存在しない場合は作成
    OUTPUT_FILE.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    tree = ET.ElementTree(rss)

    # XMLを読みやすく整形
    ET.indent(
        tree,
        space="  ",
    )

    tree.write(
        OUTPUT_FILE,
        encoding="utf-8",
        xml_declaration=True,
    )

    print()
    print(f"RSSを出力しました: {OUTPUT_FILE}")


# ============================================================
# 結果表示
# ============================================================

def print_articles(articles):
    """取得結果をコンソールへ表示する。"""
    print()
    print(f"取得件数: {len(articles)}件")
    print("-" * 70)

    for article in articles:
        if article["published_at"] is not None:
            date_text = article[
                "published_at"
            ].strftime("%Y-%m-%d")
        else:
            date_text = "日付なし"

        if article["categories"]:
            category_text = ", ".join(
                article["categories"]
            )
        else:
            category_text = "カテゴリなし"

        print(f"日付       : {date_text}")
        print(f"カテゴリ   : {category_text}")
        print(f"タイトル   : {article['title']}")
        print(f"URL        : {article['url']}")
        print("-" * 70)


# ============================================================
# メイン処理
# ============================================================

def main():
    articles = get_news()

    print_articles(articles)
    create_rss(articles)


if __name__ == "__main__":
    main()