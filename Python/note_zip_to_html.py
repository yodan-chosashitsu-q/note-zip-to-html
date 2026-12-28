#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# note ZIP to HTML
# Version: 1.0.3
# Distribution: Yodan Chosashitsu Q
# MIT License
#
# Copyright (c) 2026 Yodan Chosashitsu Q
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
# SPDX-License-Identifier: MIT

"""
note公式エクスポートZIPを、画像・添付ファイル込みの単一HTMLへ変換する。

対象環境:
    - Ubuntu / Linux
    - Windows PowerShell

設計方針:
    - noteの画面を完全再現することは目的にしない。
    - 自分の記事と画像を、後から普通に読める一個のHTMLとして保存する。
    - ZIPは展開せず直接読む。
    - 実際に確認できた構造だけを扱い、未確認のLaTeX構文を推測変換しない。
    - HTML/CSS/JavaScriptの生成にはstring.Templateを使い、巨大f-stringへ戻さない。
    - 完成ファイルは一時ファイルへ書いた後、fsyncとos.replaceで置換する。

Version 1.03:
    - 画像と添付を分割して保存し、記事の重複を本文処理より先に除外。
    - 本文の許可要素を限定。画像は画面に近づいた時点で読み込む。

Version 1.01:
    - 同一内容の画像・添付ファイルはSHA-256で判定し、HTML内の実データを再利用。
    - 変換終了時に、参照件数・実データ件数・同一ハッシュ再利用件数を表示。
    - 前の記事／次の記事に記事タイトルを表示。
    - noteエクスポートで確認した範囲の単純なLaTeX数式をHTML表示へ変換。
    - 平方根はMathMLで表示。

"""

from pathlib import Path
from string import Template
from zipfile import ZipFile, BadZipFile
from html.parser import HTMLParser
import argparse
import base64
import html
import hashlib
import secrets
import time
import sys
import zlib
import os
import re
import tempfile
import xml.etree.ElementTree as ET
from datetime import datetime
from email.utils import parsedate_to_datetime
from urllib.parse import unquote


# =============================================================================
# 基本設定
# =============================================================================

DEFAULT_SITE_TITLE = "noteアーカイブ"

# note公式エクスポートとして現実的でない巨大入力を、無制限に読み込まないための
# 上限。元ZIPは一切書き換えない。
MAX_MEMBER_BYTES = 100 * 1024 * 1024
MAX_TOTAL_UNCOMPRESSED_BYTES = 2 * 1024 * 1024 * 1024
MAX_MEMBER_COUNT = 20_000
MAX_COMPRESSION_RATIO = 1_000
ALLOWED_IMAGE_MIME_TYPES = {
    "image/jpeg", "image/png", "image/gif", "image/webp",
}

NS = {
    "content": "http://purl.org/rss/1.0/modules/content/",
    "wp": "http://wordpress.org/export/1.2/",
}


# =============================================================================
# 記事本文HTMLの安全化
# =============================================================================

class SafeArticleHTMLParser(HTMLParser):
    """
    記事本文から、ローカル保存用アーカイブに不要な能動要素を除く。

    これは汎用HTMLサニタイザーではない。noteエクスポート本文の通常の見た目を
    できるだけ残しながら、script、iframe、onclick等を落とすための防御層。
    """

    allowed = set("""
        a abbr address article aside b bdi bdo blockquote br caption cite code
        col colgroup dd del details div dl dt em figcaption figure footer h1 h2
        h3 h4 h5 h6 header hr i img ins kbd li main mark ol p pre q rp rt ruby
        s samp small span strong sub summary sup table tbody td tfoot th thead
        time tr u ul var wbr math msqrt mrow mtext mfrac mi mo mn msup msub
    """.split())
    void = {"br", "hr", "img", "col", "wbr"}
    blocked = {"script", "style", "iframe", "object", "button", "svg", "template"}
    attrs = set("class title lang dir alt width height colspan rowspan scope start reversed type datetime open".split())

    def __init__(self, assets, missing):
        super().__init__(convert_charrefs=False)
        self.assets = assets
        self.missing = missing
        self.parts = []
        self.hidden = []
        self.stack = []
        self.refs = []
        self.thumbnail = ""

    def handle_starttag(self, tag, attrs):
        if tag in self.blocked:
            self.hidden.append(tag)
        if self.hidden or tag not in self.allowed:
            return
        safe = {}
        for name, value in attrs:
            value = value or ""
            if name in self.attrs:
                if name == "class":
                    value = " ".join(c for c in value.split() if c not in {"page", "active"})
                safe[name] = value
            elif tag == "a" and name == "href":
                if re.match(r"^(?:https?://|mailto:|#)", value, re.I):
                    safe[name] = value
            elif tag == "img" and name == "src":
                if re.match(r"^(?:\./|/)?assets/", value, re.I):
                    member = find_member(self.assets.lookup, value)
                    digest = self.assets.register(member, True) if member else None
                    if digest:
                        safe["data-asset"] = digest
                    else:
                        self.missing.append(value + ("（未対応画像）" if member else ""))
                        safe["src"] = value
                elif re.match(r"^data:image/(png|jpeg|gif|webp);base64,", value, re.I):
                    safe["src"] = value
            elif tag == "a" and name == self.assets.token and value in self.assets.files:
                safe["data-attachment"] = value
                safe["download"] = dict(attrs).get("download") or "attachment.bin"
        if (tag == "a" and safe.get("href", "").lower().startswith(("https://", "http://"))
                and dict(attrs).get("target") == "_blank"):
            safe["target"] = "_blank"
            safe["rel"] = "noopener noreferrer"
        if "data-attachment" in safe:
            safe.pop("href", None)
            self.refs.append(safe["data-attachment"])
        if "data-asset" in safe:
            safe.pop("src", None)
            self.refs.append(safe["data-asset"])
            if not self.thumbnail:
                self.thumbnail = "asset:" + safe["data-asset"]
        elif tag == "img" and not self.thumbnail:
            self.thumbnail = safe.get("src", "")
        rendered = "".join(f' {k}="{html.escape(v, quote=True)}"' for k, v in safe.items())
        self.parts.append(f"<{tag}{rendered}>")
        if tag not in self.void:
            self.stack.append(tag)

    def handle_startendtag(self, tag, attrs):
        if tag in self.allowed:
            self.handle_starttag(tag, attrs)
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        if self.hidden:
            if tag == self.hidden[-1]:
                self.hidden.pop()
            return
        if tag in self.stack:
            while self.stack:
                current = self.stack.pop()
                self.parts.append(f"</{current}>")
                if current == tag:
                    break

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data.replace("<", "&lt;"))

    def handle_entityref(self, name):
        if not self.hidden:
            self.parts.append(f"&{name};")

    def handle_charref(self, name):
        if not self.hidden:
            self.parts.append(f"&#{name};")

    def close(self):
        super().close()
        while self.stack:
            self.parts.append(f"</{self.stack.pop()}>")


def validate_zip(zf):
    infos = zf.infolist()
    if len(infos) > MAX_MEMBER_COUNT:
        raise SystemExit("ZIP内のファイル数が安全上限を超えています。")
    total = 0
    for info in infos:
        if info.flag_bits & 0x1:
            raise SystemExit("暗号化されたZIPには対応していません。")
        if info.file_size > MAX_MEMBER_BYTES:
            raise SystemExit(
                f"ZIP内のファイルが大きすぎます: {info.filename}"
            )
        if info.file_size and info.compress_size == 0:
            raise SystemExit(f"ZIP内の圧縮情報が不正です: {info.filename}")
        if (info.compress_size > 0 and
                info.file_size / info.compress_size > MAX_COMPRESSION_RATIO):
            raise SystemExit(f"ZIP内の圧縮率が安全上限を超えています: {info.filename}")
        total += info.file_size
        if total > MAX_TOTAL_UNCOMPRESSED_BYTES:
            raise SystemExit(
                "ZIP展開後の合計サイズが安全上限を超えています。"
            )


def normalize_member_name(name):
    return unquote(name).replace("\\", "/").lstrip("./")


def make_member_lookup(zf):
    lookup = {}
    for info in zf.infolist():
        if info.is_dir():
            continue
        key = normalize_member_name(info.filename).lower()
        if key in lookup:
            raise SystemExit(f"ZIP内のファイル名が重複しています: {info.filename}")
        lookup[key] = info.filename
    return lookup


def find_member(lookup, requested):
    key = normalize_member_name(requested).lower()
    if key in lookup:
        return lookup[key]

    # ZIPの最上位にアカウント名等のフォルダが付く場合もあるため、末尾一致を使う。
    suffix = "/" + key
    matches = [
        actual
        for normalized, actual in lookup.items()
        if normalized.endswith(suffix)
    ]
    return matches[0] if len(matches) == 1 else None


# =============================================================================
# XML・日付の基本処理
# =============================================================================

def detect_safe_image_mime(data):
    """実データの先頭を確認し、安全に埋め込む画像形式だけを返す。"""
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if len(data) >= 12 and data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def parse_export_xml(data, xml_name):
    """DTD・ENTITY宣言を拒否してから標準ElementTreeで解析する。"""
    class ExportTree(ET.TreeBuilder):
        def doctype(self, name, pubid, system):
            raise ValueError(f"DTDを含むXMLは読み込みません: {xml_name}")

    return ET.parse(data, parser=ET.XMLParser(target=ExportTree())).getroot()


def text_of(element, tag, default=""):
    child = element.find(tag, NS)
    if child is None or child.text is None:
        return default
    return child.text


def format_date(value):
    if not value:
        return ""
    try:
        dt = datetime.strptime(value, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return value
    return f"{dt.year}年{dt.month}月{dt.day}日"


# =============================================================================
# assets画像をBase64で単一HTMLへ埋め込む
# =============================================================================

BLOCK = 192 * 1024  # 3の倍数にしてBase64の途中にパディングを入れない


class Assets:
    """ZIPのメンバー名とハッシュだけを保持し、実データは保存時に再読込する。"""
    def __init__(self, zf):
        self.zip = zf
        self.lookup = make_member_lookup(zf)
        self.cache = {}
        self.files = {}
        self.token = "data-ref-" + secrets.token_hex(16)
        self.warnings = []
        self.duplicates = 0

    def register(self, member, image):
        if member not in self.cache:
            sha = hashlib.sha256()
            with self.zip.open(member) as source:
                chunk = source.read(BLOCK)
                mime = detect_safe_image_mime(chunk)
                while chunk:
                    sha.update(chunk)
                    chunk = source.read(BLOCK)
            self.cache[member] = sha.hexdigest(), mime
        digest, mime = self.cache[member]
        if image and not mime:
            return None
        self.files[digest] = member, mime
        return digest

    def write(self, stream, used):
        for i, digest in enumerate(used, 1):
            member, mime = self.files[digest]
            if i == 1 or i % 50 == 0 or i == len(used):
                print(f"画像・添付の保存: {i}/{len(used)}", flush=True)
            stream.write(f'<script type="application/octet-stream" id="asset-{digest}" data-mime="{mime or ""}">')
            sha = hashlib.sha256()
            with self.zip.open(member) as source:
                for chunk in iter(lambda: source.read(BLOCK), b""):
                    sha.update(chunk)
                    stream.write(base64.b64encode(chunk).decode("ascii"))
            if sha.hexdigest() != digest:
                raise ValueError("処理中に入力データが変化しました。")
            stream.write("</script>\n")


def safe_attachment_download_name(member_name):
    """添付ファイルの保存名をWindows / Linux向けに最小限整形する。"""
    filename = normalize_member_name(member_name).rsplit("/", 1)[-1]
    filename = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", filename)
    filename = re.sub(r"\s+", " ", filename).strip(" .")
    if re.match(r"^(?:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\.|$)", filename, re.I):
        filename = "_" + filename
    return filename or "attachment.bin"


def embed_attachments(content, zf, lookup, asset_store):
    """
    note公式エクスポートで確認した、単独p要素内の /assets/ファイル名 だけを
    添付参照として扱う。添付内容は解析・展開・実行・表示せず、
    application/octet-streamのBase64ダウンロードとしてそのまま内包する。
    同一内容の添付データは、SHA-256をキーに再利用する。
    """
    pattern = re.compile(
        r'<p(?P<attrs>\s[^>]*)?>\s*'
        r'(?P<path>/assets/[^<>\r\n]+?)\s*</p>',
        re.IGNORECASE,
    )
    missing = []
    embedded_count = 0

    def replace(match):
        nonlocal embedded_count
        visible_path = html.unescape(match.group("path")).strip()
        if ("\\" in visible_path or "\x00" in visible_path
                or "?" in visible_path or "#" in visible_path):
            return match.group(0)

        requested = normalize_member_name(unquote(visible_path))
        parts = requested.split("/")
        if (len(parts) != 2 or parts[0].lower() != "assets"
                or not parts[1] or parts[1] in (".", "..")
                or any(ord(char) < 32 for char in requested)):
            return match.group(0)

        member = find_member(lookup, requested)
        if member is None:
            missing.append(requested)
            return match.group(0)

        info = zf.getinfo(member)
        member_parts = normalize_member_name(member).split("/")
        if (info.is_dir() or len(member_parts) < 2
                or member_parts[-2].lower() != "assets"
                or member_parts[-1].lower() != parts[1].lower()):
            missing.append(requested + "（安全な添付参照として確認できません）")
            return match.group(0)

        digest = asset_store.register(member, False)
        download_name = safe_attachment_download_name(member)
        escaped_name = html.escape(download_name)
        escaped_download = html.escape(download_name, quote=True)
        embedded_count += 1
        return (
            '<p class="attachment-download">'
            f'<a {asset_store.token}="{digest}" download="{escaped_download}">'
            f'添付ファイルをダウンロード（{escaped_name}）'
            '</a></p>'
        )

    return pattern.sub(replace, content), missing, embedded_count


# =============================================================================
# 検証済み範囲だけの単純LaTeX array表変換
# =============================================================================

# 対応対象は、Dirty English Phrasebookで実際に現れた程度の単純なarray表。
# 記事名、行数、セル内容、列数は固定しない。
# 一方、数式、入れ子、multicolumn等まで扱う汎用LaTeX処理にはしない。
SIMPLE_ARRAY_PATTERN = re.compile(
    r"\$\$\s*(?:<br\b[^>]*>\s*)*"
    r"\\begin\{array\}\{(?P<spec>[^}]*)\}"
    r"(?P<body>.*?)"
    r"\\end\{array\}"
    r"\s*(?:<br\b[^>]*>\s*)*\$\$",
    re.DOTALL | re.IGNORECASE,
)


def split_latex_unescaped(text, delimiter):
    """
    バックスラッシュでエスケープされていない区切りだけで分割する。

    今回必要な「&によるセル分割」に限定した小さな補助関数。
    """
    parts = []
    current = []
    index = 0
    while index < len(text):
        char = text[index]
        if char == "\\" and index + 1 < len(text):
            current.append(char)
            current.append(text[index + 1])
            index += 2
            continue
        if text.startswith(delimiter, index):
            parts.append("".join(current))
            current = []
            index += len(delimiter)
            continue
        current.append(char)
        index += 1
    parts.append("".join(current))
    return parts


def latex_cell_to_text(cell):
    """
    Phrasebook表で確認できた、ごく単純なセル文字列だけを通常文字へ戻す。

    未知のLaTeX命令が残った場合はNoneを返し、表全体を変換しない。
    """
    value = re.sub(r"<br\b[^>]*>", " ", cell, flags=re.IGNORECASE)
    value = value.strip()

    # 行頭・行末の罫線命令。
    value = re.sub(r"^\s*\\hline\s*", "", value)
    value = re.sub(r"\s*\\hline\s*$", "", value)

    # 単純な文字装飾。中身に波括弧を含まない範囲だけ扱う。
    wrappers = (
        "text", "textrm", "texttt", "mathrm", "mathbf", "mathit",
        "operatorname",
    )
    wrapper_pattern = re.compile(
        r"\\(?:" + "|".join(wrappers) + r")\{([^{}]*)\}"
    )
    previous = None
    while previous != value:
        previous = value
        value = wrapper_pattern.sub(r"\1", value)

    replacements = {
        r"\&": "&",
        r"\%": "%",
        r"\#": "#",
        r"\_": "_",
        r"\$": "$",
        r"\{": "{",
        r"\}": "}",
        r"\textasciitilde": "~",
        r"\textbackslash": "\\",
        "~": " ",
    }
    for source, target in replacements.items():
        value = value.replace(source, target)

    value = html.unescape(value)
    value = re.sub(r"\s+", " ", value).strip()

    # ここに未知の命令が残る表は、誤変換しない。
    if re.search(r"\\[A-Za-z]+", value):
        return None
    if "{" in value or "}" in value:
        return None
    return value


def parse_simple_array(spec, body):
    """
    単純array表を行列へ変換する。

    戻り値:
        成功: (alignments, rows)
        失敗: None
    """
    compact_spec = re.sub(r"\s+", "", spec)
    alignments = [char for char in compact_spec if char in "lcr"]
    if not alignments:
        return None

    # p{...}、@{...}、*{...}等は今回未検証なので扱わない。
    if re.sub(r"[|lcr]", "", compact_spec):
        return None

    cleaned = re.sub(r"<br\b[^>]*>", "\n", body, flags=re.IGNORECASE)

    # noteのエクスポートでは、LaTeX arrayの列区切り & がHTMLエンティティ
    # &amp; として保存される実例がある。array本体の中だけ元の & に戻してから
    # セル分割する。HTML全体へ一律置換はしない。
    cleaned = cleaned.replace("&amp;", "&")
    cleaned = cleaned.strip()

    # LaTeXの行区切り「\\」で分割する。
    raw_rows = re.split(r"(?<!\\)\\\\", cleaned)
    rows = []
    for raw_row in raw_rows:
        raw_row = re.sub(r"^\s*\\hline\s*", "", raw_row)
        raw_row = re.sub(r"\s*\\hline\s*$", "", raw_row)
        if not raw_row.strip():
            continue

        raw_cells = split_latex_unescaped(raw_row, "&")
        if len(raw_cells) != len(alignments):
            return None

        cells = []
        for raw_cell in raw_cells:
            converted = latex_cell_to_text(raw_cell)
            if converted is None:
                return None
            cells.append(converted)
        rows.append(cells)

    if not rows:
        return None
    return alignments, rows


def simple_array_to_html(alignments, rows):
    """
    最初の行を見出し行として扱う。

    Phrasebook実例が見出し行を持つための仕様。見出しのない表にはまだ遭遇して
    いないので、推測による自動判定は追加しない。
    """
    alignment_classes = {
        "l": "align-left",
        "c": "align-center",
        "r": "align-right",
    }

    header = rows[0]
    body = rows[1:]

    head_cells = "".join(
        f'<th class="{alignment_classes[alignment]}">'
        f"{html.escape(cell)}</th>"
        for alignment, cell in zip(alignments, header)
    )

    body_rows = []
    for row in body:
        body_cells = "".join(
            f'<td class="{alignment_classes[alignment]}">'
            f"{html.escape(cell)}</td>"
            for alignment, cell in zip(alignments, row)
        )
        body_rows.append(f"<tr>{body_cells}</tr>")

    return (
        '<div class="latex-table-wrap">'
        '<table class="latex-array-table">'
        f"<thead><tr>{head_cells}</tr></thead>"
        f"<tbody>{''.join(body_rows)}</tbody>"
        "</table>"
        "</div>"
    )


def convert_simple_latex_array_tables(content, article_title=""):
    """
    解析に成功した単純array表だけをHTML表へ変換する。

    一つでも想定外の要素がある表は、原文をそのまま残す。これにより「対応した
    つもりで内容を壊す」ことを避ける。
    """
    converted_count = 0
    skipped_count = 0

    def replace(match):
        nonlocal converted_count, skipped_count
        parsed = parse_simple_array(match.group("spec"), match.group("body"))
        if parsed is None:
            skipped_count += 1
            return match.group(0)
        alignments, rows = parsed
        # 見出しだけで本文行がないものは表として変換しない。
        if len(rows) < 2:
            skipped_count += 1
            return match.group(0)
        converted_count += 1
        return simple_array_to_html(alignments, rows)

    converted = SIMPLE_ARRAY_PATTERN.sub(replace, content)

    if converted_count:
        label = article_title or "無題"
        print(
            f"{label}: 単純LaTeX array表をHTML表へ変換 "
            f"({converted_count}件)",
            flush=True,
        )
    if skipped_count:
        label = article_title or "無題"
        print(
            f"注意: {label}: 未対応構文を含むLaTeX array表を原文のまま保持 "
            f"({skipped_count}件)",
            flush=True,
        )

    return converted


# =============================================================================
# noteで確認した範囲の単純LaTeX数式変換
# =============================================================================
SIMPLE_MATH_PATTERN = re.compile(r"\$\$(?P<body>.*?)\$\$", re.DOTALL)


def convert_simple_latex_math(content):
    def replace(match):
        value = re.sub(r"<br\b[^>]*>", " ", match.group("body"), flags=re.IGNORECASE)
        value = html.unescape(value).strip()
        value = re.sub(r"\\begin\{aligned\}|\\end\{aligned\}", "", value)
        value = value.replace("&", "")
        value = re.sub(r"\\\\\s*", "<br>", value)
        value = value.replace(r"\equiv", "≡")
        value = value.replace(r"\ldots", "…")
        value = re.sub(r"\\pmod\{([^{}]+)\}", r" (mod \1)", value)
        value = value.replace(r"\pm", "±")
        value = re.sub(r"\\left\\lfloor\s*(\\frac\{[^{}]+\}\{[^{}]+\})\s*\\right\\rfloor", r"⌊\1⌋", value)
        value = re.sub(r"\\frac\{([^{}]+)\}\{([^{}]+)\}", r'<span class="math-frac"><span>\1</span><span>\2</span></span>', value)
        value = re.sub(r"\\sqrt\{([^{}]+)\}", r'<math class="latex-math-root"><msqrt><mrow><mtext>\1</mtext></mrow></msqrt></math>', value)
        value = re.sub(r"\^\{([^{}]+)\}|\^([A-Za-z0-9])", lambda m: "<sup>" + (m.group(1) or m.group(2)) + "</sup>", value)
        value = re.sub(r"_\{([^{}]+)\}|_([A-Za-z0-9])", lambda m: "<sub>" + (m.group(1) or m.group(2)) + "</sub>", value)
        value = value.replace(r"\ ", " ")
        if re.search(r"\\[A-Za-z]+", value):
            return match.group(0)
        value = value.replace("{", "").replace("}", "")
        return '<span class="latex-math">' + value + '</span>'
    return SIMPLE_MATH_PATTERN.sub(replace, content)


# =============================================================================
# サイト名・エクスポート日時から出力ファイル名を作る
# =============================================================================

def safe_filename_part(value):
    """Windows / Linuxの双方で扱いやすいファイル名へ最小限整形する。"""
    value = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', value)
    value = re.sub(r'\s+', ' ', value).strip(' .')
    return value or DEFAULT_SITE_TITLE


def parse_export_datetime(value):
    """RSS channel/pubDate を解析する。解析不能ならNone。"""
    if not value:
        return None
    try:
        return parsedate_to_datetime(value)
    except (TypeError, ValueError, OverflowError):
        return None


def fallback_file_datetime(zip_file):
    """エクスポート日時が無い場合はZIPの更新日時、取得不能なら変換時刻。"""
    try:
        return datetime.fromtimestamp(zip_file.stat().st_mtime).astimezone()
    except (OSError, OverflowError, ValueError):
        return datetime.now().astimezone()


def default_output_path(zip_file, site_title, export_datetime=None):
    dt = export_datetime or fallback_file_datetime(zip_file)
    stamp = dt.strftime('%Y%m%d_%H%M%S')
    name = f'{safe_filename_part(site_title)}_{stamp}.html'
    return zip_file.with_name(name)


# =============================================================================
# ZIPから記事を読み込む
# =============================================================================

def load_articles(zf, asset_store):
    articles = []
    all_missing_files = []
    seen = set()
    position = -1
    site_title = ""
    export_datetime = None
    lookup = asset_store.lookup
    xml_names = sorted(
        name
        for name in zf.namelist()
        if name.lower().endswith(".xml")
    )
    if not xml_names:
        raise SystemExit("ZIP内にXMLファイルが見つかりません。")
    for xml_name in xml_names:
        print(f"読み込み: {xml_name}", flush=True)
        try:
            with zf.open(xml_name) as source:
                root = parse_export_xml(source, xml_name)
        except (ET.ParseError, ValueError, LookupError) as error:
            asset_store.warnings.append(xml_name)
            print(
                f"XML解析エラー: {xml_name}: {error}",
                flush=True,
            )
            continue
        channel = root.find("channel")
        if channel is None:
            asset_store.warnings.append(xml_name)
            print(
                f"channel要素が見つかりません: {xml_name}",
                flush=True,
            )
            continue
        if not site_title:
            site_title = (
                channel.findtext("title", default="") or ""
            ).strip()
        if export_datetime is None:
            export_datetime = parse_export_datetime(
                channel.findtext("pubDate", default="") or ""
            )
        for item in channel.findall("item"):
            status = text_of(item, "wp:status")
            post_type = text_of(item, "wp:post_type")
            if post_type != "post":
                continue
            if status not in ("publish", "draft"):
                continue
            title = (
                item.findtext("title", default="") or ""
            ).strip() or "無題"
            source_url = (item.findtext("link", default="") or "").strip()
            try:
                post_id = int(
                    text_of(item, "wp:post_id", "0")
                )
            except ValueError:
                post_id = 0
            published_raw = text_of(item, "wp:post_date")
            modified_raw = text_of(item, "wp:post_modified")
            position += 1
            key = ("id", post_id) if post_id else ("title", title, published_raw)
            if key in seen:
                asset_store.duplicates += 1
                continue
            seen.add(key)
            if len(seen) % 100 == 0:
                print(f"記事の変換: {len(seen)}件", flush=True)
            source = item.find("content:encoded", NS)
            content = (
                source.text
                if source is not None and source.text
                else ""
            )
            missing = []
            content, attachment_missing, attachment_count = embed_attachments(content, zf, lookup, asset_store)
            missing.extend(attachment_missing)
            if attachment_count:
                print(f"{title}: 添付ファイルをHTML内部へ埋め込み ({attachment_count}件)", flush=True)
            content = convert_simple_latex_array_tables(
                content, title
            )
            content = convert_simple_latex_math(content)
            parser = SafeArticleHTMLParser(asset_store, missing)
            parser.feed(content)
            parser.close()
            content = "".join(parser.parts)
            thumbnail_src = parser.thumbnail
            if parser.hidden:
                asset_store.warnings.append(title + "（閉じていない非表示タグ）")
            all_missing_files.extend(
                (title, name) for name in missing
            )
            anchor = (
                f"post-{post_id}"
                if post_id
                else f"post-index-{position}"
            )
            articles.append({
                "title": title,
                "url": source_url,
                "id": post_id,
                "anchor": anchor,
                "status": status,
                "content": content,
                "thumbnail_src": thumbnail_src,
                "refs": parser.refs,
                "published_raw": published_raw,
                "published": format_date(published_raw),
                "modified_raw": modified_raw,
                "modified": format_date(modified_raw),
            })
    return (
        articles,
        all_missing_files,
        site_title or DEFAULT_SITE_TITLE,
        export_datetime,
        asset_store,
    )


# =============================================================================
# 同一エクスポート内の記事リンクをローカルアンカーへ置換
# =============================================================================
def rewrite_local_article_links(items):
    """XML内の記事URLと完全一致するhrefだけをローカルアンカーへ置換する。"""
    url_to_anchor = {
        item["url"]: item["anchor"]
        for item in items
        if item.get("url") and item.get("anchor")
    }
    pattern = re.compile(
        r"href=(?P<q>[\"'])(?P<url>[^\"']+)(?P=q)",
        re.IGNORECASE,
    )
    for item in items:
        def replace(match):
            anchor = url_to_anchor.get(html.unescape(match.group("url")))
            if anchor is None:
                return match.group(0)
            return f'href="#{html.escape(anchor, quote=True)}"'
        item["content"] = pattern.sub(replace, item["content"])
    return items

# =============================================================================
# 記事の重複除去・一覧・個別ページ
# =============================================================================

def make_index_entries(items, draft=False):
    if not items:
        return '<p class="empty">記事はありません。</p>'

    rows = []
    for item in items:
        title = html.escape(item["title"])
        anchor = html.escape(item["anchor"])
        if draft:
            date_text = (
                "最終更新 " + item["modified"]
                if item["modified"]
                else ""
            )
            badge = '<span class="draft-badge">下書き</span>'
        else:
            date_text = item["published"]
            badge = ""

        thumbnail = ""
        if item.get("thumbnail_src"):
            if item["thumbnail_src"].startswith("asset:"):
                source = f'data-asset="{item["thumbnail_src"][6:]}"'
            else:
                source = f'src="{html.escape(item["thumbnail_src"], quote=True)}"'
            thumbnail = (
                f'<img class="index-thumbnail" {source} '
                f'alt="" loading="lazy">'
            )

        rows.append(f"""
<li class="index-item">
    <a class="index-main-link" href="#{anchor}">
        <div class="index-text">
            <div class="index-title-line">
                <span class="article-link">{title}</span>
                {badge}
            </div>
            <div class="index-date">{html.escape(date_text)}</div>
        </div>
        {thumbnail}
    </a>
</li>
""")
    return "\n".join(rows)


def make_article_page(item, previous=None, next_item=None):
    anchor = html.escape(item["anchor"])
    title = html.escape(item["title"])

    meta_lines = []
    if item["status"] == "publish":
        if item["published"]:
            meta_lines.append(
                "公開 " + html.escape(item["published"])
            )
        if (
            item["modified_raw"]
            and item["modified_raw"] != item["published_raw"]
            and item["modified"]
        ):
            meta_lines.append(
                "最終更新 " + html.escape(item["modified"])
            )
    elif item["modified"]:
        meta_lines.append(
            "最終更新 " + html.escape(item["modified"])
        )

    meta_html = (
        '<div class="article-meta">'
        + "<br>".join(meta_lines)
        + "</div>"
        if meta_lines
        else ""
    )

    draft_badge = (
        '<div class="draft-notice">下書き</div>'
        if item["status"] == "draft"
        else ""
    )

    if previous is None:
        previous_link = (
            '<span class="disabled">← 前の記事</span>'
        )
    else:
        previous_link = (
            f'<a href="#{html.escape(previous["anchor"])}" '
            f'title="{html.escape(previous["title"], quote=True)}">'
            f'← 前の記事<br><span class="nav-article-title">'
            f'{html.escape(previous["title"])}</span></a>'
        )

    if next_item is None:
        next_link = (
            '<span class="disabled">次の記事 →</span>'
        )
    else:
        next_link = (
            f'<a href="#{html.escape(next_item["anchor"])}" '
            f'title="{html.escape(next_item["title"], quote=True)}">'
            f'次の記事 →<br><span class="nav-article-title">'
            f'{html.escape(next_item["title"])}</span></a>'
        )

    return f"""
<section class="page article-page" data-page="{anchor}">
<nav class="article-top-nav"><a href="#index">← 記事一覧</a></nav>
{draft_badge}
<h1 class="article-title">{title}</h1>
{meta_html}
<div class="article-body">{item["content"]}</div>
<nav class="article-bottom-nav">
    <div>{previous_link}</div>
    <div><a href="#index">記事一覧</a></div>
    <div>{next_link}</div>
</nav>
</section>
"""


# =============================================================================
# 入出力パス
# =============================================================================

def run_gui(output=None):
    """GUI操作はメインスレッド、変換は作業スレッドで実行する。"""
    import queue
    import threading
    from contextlib import redirect_stdout
    try:
        import tkinter as tk
        from tkinter import filedialog, ttk
        from tkinter.scrolledtext import ScrolledText
    except ImportError:
        raise SystemExit("Tkinterが必要です。コマンドラインからZIPを直接指定することもできます。")
    try:
        root = tk.Tk()
    except tk.TclError as error:
        raise SystemExit(f"画面を開けません。ZIPを引数に指定してください。{error}")

    root.title("note ZIP to HTML   1.0.3")
    root.minsize(520, 390)
    frame = ttk.Frame(root, padding=18)
    frame.pack(fill="both", expand=True)
    status = tk.StringVar(value="noteのエクスポートZIPを選択してください")
    ttk.Label(frame, textvariable=status, font="TkHeadingFont").pack(anchor="w")
    bar = ttk.Progressbar(frame, mode="indeterminate")
    bar.pack(fill="x", pady=12)
    log = ScrolledText(frame, height=16, width=76, wrap="word", state="disabled")
    log.pack(fill="both", expand=True)
    ttk.Label(frame, text="下書きと添付も収録します。同名のHTMLは保存時に置き換わります。").pack(anchor="w", pady=10)
    events = queue.Queue(maxsize=512)
    busy = False

    class Reporter:
        def write(self, text):
            if text:
                events.put(("log", text))
            return len(text)

        def flush(self):
            pass

    def worker(path):
        try:
            with redirect_stdout(Reporter()):
                warning = convert_file(resolve_input_zip(path), output)
            events.put(("done", "警告付きで変換完了" if warning else "変換完了"))
        except (Exception, SystemExit) as error:
            events.put(("error", str(error) or type(error).__name__))

    def poll():
        nonlocal busy
        log.configure(state="normal")
        for _ in range(128):
            try:
                kind, message = events.get_nowait()
            except queue.Empty:
                break
            if kind == "log":
                log.insert("end", message)
                if message.startswith(("読み込み:", "記事の変換:", "画像・添付の保存:", "HTMLを書き込")):
                    status.set(message[:48])
                continue
            busy = False
            bar.stop()
            bar.configure(mode="determinate", value=100 if kind == "done" else 0)
            if kind == "error":
                status.set("変換できませんでした")
                log.insert("end", "\n" + message)
            else:
                status.set(message)
            choose.configure(state="normal")
            close.configure(state="normal")
            break
        log.see("end")
        log.configure(state="disabled")
        if busy:
            root.after(60, poll)

    def start():
        nonlocal busy
        if busy:
            return
        path = filedialog.askopenfilename(parent=root, title="noteのエクスポートZIPを選択",
                                          filetypes=[("ZIPファイル", "*.zip")])
        if not path:
            return
        busy = True
        for button in (choose, close):
            button.configure(state="disabled")
        status.set("ZIPを確認しています")
        log.configure(state="normal")
        log.delete("1.0", "end")
        log.insert("end", path + "\n")
        log.configure(state="disabled")
        bar.configure(mode="indeterminate", value=0)
        bar.start()
        threading.Thread(target=worker, args=(path,)).start()
        root.after(60, poll)

    choose = ttk.Button(frame, text="ZIPを選んで変換", command=start)
    choose.pack(side="left")
    close = ttk.Button(frame, text="閉じる", command=root.destroy)
    close.pack(side="right")
    root.protocol("WM_DELETE_WINDOW", lambda: None if busy else root.destroy())
    root.after(100, start)
    root.mainloop()
    return 0


def resolve_input_zip(argument):
    path = Path(argument).expanduser()

    try:
        path = path.resolve(strict=True)
    except FileNotFoundError:
        raise SystemExit(f"指定されたZIPが見つかりません: {path}")

    if not path.is_file() or path.suffix.lower() != ".zip":
        raise SystemExit(
            "noteエクスポートのZIPファイルを指定してください。"
        )
    return path


def choose_output_path(
    zip_file,
    output_argument=None,
    site_title=DEFAULT_SITE_TITLE,
    export_datetime=None,
):
    if output_argument:
        output = Path(output_argument).expanduser()
        if output.suffix.lower() != ".html":
            output = output.with_suffix(".html")
        if output.is_symlink():
            raise SystemExit("保存先にはシンボリックリンク以外のファイルを指定してください。")
        return output.absolute()
    return default_output_path(zip_file, site_title, export_datetime)


# =============================================================================
# 安全な保存
# =============================================================================

def write_text_atomic(path, writer):
    """
    完成名へ直接書かず、同じディレクトリの一時ファイルへ書いてから置換する。

    Ubuntu / Windows PowerShellで確認するPC版の保存方式。Android専用の削除先行
    処理は入れない。旧完成ファイルを先に消すと、新規保存失敗時に旧版まで失う
    ためである。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(
        prefix=path.name + ".",
        suffix=".tmp",
        dir=str(path.parent),
    )
    try:
        with os.fdopen(
            fd, "w", encoding="utf-8", newline="\n"
        ) as stream:
            writer(stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_name, path)
    except BaseException:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise


# =============================================================================
# 最終HTML
# =============================================================================

# CSSは「見栄えが好きだった」makehtml.py系を基準に戻している。
# 特にblockquoteを狭めないこと、上下余白、文字色、ダークモード時の色を保持。
# 画像キャプションだけを中央寄せし、figure全体へtext-align:centerは指定しない。
HTML_TEMPLATE = Template(r"""<!doctype html>
<html lang="ja">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="referrer" content="no-referrer">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src data:; style-src 'sha256-$style_hash'; script-src 'sha256-$script_hash'; base-uri 'none'; form-action 'none'">
<title>$site_title</title>
<style>
/* ========================================================
   基本
   ======================================================== */
:root {
    color-scheme: light dark;
}
* {
    box-sizing: border-box;
}
html {
    scroll-behavior: smooth;
}
body {
    margin: 0;
    background: #f2f2f2;
    color: #222;
    font-family:
        -apple-system,
        BlinkMacSystemFont,
        "Segoe UI",
        "Yu Gothic",
        "YuGothic",
        "Hiragino Kaku Gothic ProN",
        Meiryo,
        sans-serif;
    line-height: 1.9;
}
main {
    width: 100%;
    max-width: 820px;
    min-height: 100vh;
    margin: 0 auto;
    padding: 40px 30px 100px;
    background: #fff;
}
/* ========================================================
   ページ切り替え
   ======================================================== */
.page {
    display: none;
}
.page.active {
    display: block;
}
/* ========================================================
   記事一覧
   ======================================================== */
.site-header {
    margin-bottom: 3em;
}
.site-title {
    margin: 0 0 0.3em;
    font-size: 2em;
    line-height: 1.4;
}
.site-summary {
    margin: 0;
    color: #777;
    font-size: 0.9em;
}
.index-section {
    margin: 3em 0;
}
.index-section h2 {
    margin-bottom: 1em;
    padding-bottom: 0.3em;
    border-bottom: 1px solid #ccc;
}
.article-index {
    margin: 0;
    padding: 0;
    list-style: none;
}
.index-item {
    padding: 1.1em 0;
    border-bottom: 1px solid #e5e5e5;
}
.index-main-link {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 1.2em;
    color: inherit;
    text-decoration: none;
}
.index-text {
    min-width: 0;
    flex: 1 1 auto;
}
.index-thumbnail {
    display: block;
    flex: 0 0 112px;
    width: 112px;
    height: 76px;
    margin: 0;
    border-radius: 5px;
    object-fit: cover;
    background: #eee;
}
.index-title-line {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 0.5em;
}
.article-link {
    color: inherit;
    font-size: 1.05em;
    font-weight: 600;
    text-decoration: none;
}
.index-main-link:hover .article-link {
    text-decoration: underline;
}
.index-date {
    margin-top: 0.25em;
    color: #777;
    font-size: 0.85em;
}
.draft-badge {
    display: inline-block;
    padding: 0.05em 0.5em;
    border-radius: 4px;
    background: #ead28a;
    color: #333;
    font-size: 0.72em;
    vertical-align: middle;
}
.empty {
    color: #777;
}
/* ========================================================
   記事
   ======================================================== */
.article-top-nav {
    margin-bottom: 2.5em;
}
.article-top-nav a {
    color: #666;
    font-size: 0.9em;
    text-decoration: none;
}
.article-top-nav a:hover {
    text-decoration: underline;
}
.article-title {
    margin-top: 0;
    line-height: 1.45;
}
.article-meta {
    margin: 1em 0 2.5em;
    color: #777;
    font-size: 0.9em;
}
.draft-notice {
    display: inline-block;
    margin-bottom: 1em;
    padding: 0.2em 0.75em;
    border-radius: 4px;
    background: #ead28a;
    color: #333;
    font-size: 0.85em;
    font-weight: bold;
}
/* ========================================================
   記事本文
   ======================================================== */
.article-body {
    overflow-wrap: anywhere;
}
.article-body p {
    margin: 1.25em 0;
}
.article-body h2 {
    margin-top: 2.8em;
    margin-bottom: 1em;
    padding-bottom: 0.25em;
    border-bottom: 1px solid #ccc;
    line-height: 1.5;
}
.article-body h3 {
    margin-top: 2.2em;
    line-height: 1.5;
}
.article-body h4 {
    margin-top: 2em;
}
.article-body img {
    display: block;
    max-width: 100%;
    height: auto;
    margin: 2em auto;
}
.article-body figure {
    margin: 2.5em 0;
}
.article-body figure > figcaption {
    display: block;
    width: 100%;
    margin: 0.7em auto 2em;
    color: #777;
    font-size: 0.85em;
    text-align: center !important;
}
.article-body blockquote {
    margin: 2em 0;
    padding: 0.4em 0 0.4em 1.3em;
    border-left: 4px solid #bbb;
    color: #555;
}
.article-body blockquote p:first-child {
    margin-top: 0;
}
.article-body blockquote p:last-child {
    margin-bottom: 0;
}
.article-body hr {
    margin: 3.5em 0;
    border: 0;
    border-top: 1px solid #ccc;
}
.article-body .attachment-download a {
    display: inline-block;
    padding: 0.45em 0.75em;
    border: 1px solid #bbb;
    border-radius: 5px;
    color: inherit;
    text-decoration: none;
}
.article-body .attachment-download a:hover { text-decoration: underline; }
.latex-math { font-family: "Cambria Math", "Times New Roman", serif; }
.latex-math-root { font: inherit; vertical-align: middle; }
.math-frac { display: inline-grid; grid-template-rows: auto auto; vertical-align: middle; text-align: center; line-height: 1.15; }
.math-frac > span:first-child { padding: 0 0.15em 0.08em; border-bottom: 1px solid currentColor; }
.math-frac > span:last-child { padding: 0.08em 0.15em 0; }
/* ========================================================
   表
   ======================================================== */
.latex-table-wrap {
    width: 100%;
    margin: 2em 0;
    overflow-x: auto;
    -webkit-overflow-scrolling: touch;
}
.article-body table {
    width: 100%;
    min-width: 720px;
    border-collapse: collapse;
}
.article-body thead {
    background: #f2f2f2;
}
.article-body th {
    font-weight: 600;
    white-space: nowrap;
}
.article-body th,
.article-body td {
    padding: 0.65em 0.8em;
    border: 1px solid #ccc;
    vertical-align: top;
}
.article-body .align-left {
    text-align: left;
}
.article-body .align-center {
    text-align: center;
}
.article-body .align-right {
    text-align: right;
}
/* ========================================================
   前後移動
   ======================================================== */
.article-bottom-nav {
    display: grid;
    grid-template-columns: 1fr auto 1fr;
    gap: 1em;
    margin-top: 5em;
    padding-top: 1.5em;
    border-top: 1px solid #ccc;
    font-size: 0.9em;
}
.article-bottom-nav div:nth-child(2) {
    text-align: center;
}
.article-bottom-nav div:nth-child(3) {
    text-align: right;
}
.article-bottom-nav a {
    color: inherit;
    text-decoration: none;
}
.article-bottom-nav a:hover {
    text-decoration: underline;
}
.disabled {
    color: #aaa;
}
/* ========================================================
   スマートフォン
   ======================================================== */
@media (max-width: 600px) {
    main {
        padding: 24px 18px 70px;
    }
    .site-title {
        font-size: 1.7em;
    }
    .index-main-link {
        gap: 0.8em;
    }
    .index-thumbnail {
        flex-basis: 88px;
        width: 88px;
        height: 60px;
    }
    .article-title {
        font-size: 1.6em;
    }
    .article-bottom-nav {
        grid-template-columns: 1fr 1fr;
        row-gap: 1.2em;
    }
    .article-bottom-nav div:nth-child(2) {
        grid-column: 1 / 3;
        grid-row: 2;
        text-align: center;
    }
    .article-bottom-nav div:nth-child(3) {
        text-align: right;
    }
}
/* ========================================================
   ダークモード
   ======================================================== */
@media (prefers-color-scheme: dark) {
    body {
        background: #171717;
        color: #ddd;
    }
    main {
        background: #222;
    }
    .site-summary,
    .index-date,
    .article-meta,
    .article-top-nav a,
    .article-body figcaption,
    .empty {
        color: #aaa;
    }
    .index-section h2,
    .index-item,
    .article-body h2,
    .article-body hr,
    .article-bottom-nav {
        border-color: #555;
    }
    .article-body blockquote {
        border-color: #777;
        color: #bbb;
    }
    .article-body thead {
        background: #333;
    }
    .article-body th,
    .article-body td {
        border-color: #555;
    }
    .disabled {
        color: #666;
    }
}
</style>
</head>
<body>
<main>
<section class="page" data-page="index">
<header class="site-header">
<h1 class="site-title">$site_title</h1>
<p class="site-summary">公開済み $published_count件　／　下書き $draft_count件</p>
</header>
<section class="index-section">
<h2>公開済み</h2>
<ul class="article-index">$published_index</ul>
</section>
$draft_index_section
</section>
$article_pages
</main>
$asset_script
<script>
(function () {
    "use strict";
    const pages = Array.from(document.querySelectorAll("main > .page"));
    function loadImage(img) {
        const data = document.getElementById("asset-" + img.dataset.asset);
        if (data && data.dataset.mime) {
            img.src = "data:" + data.dataset.mime + ";base64," + data.textContent;
        }
    }
    if ("IntersectionObserver" in window) {
        const observer = new IntersectionObserver(function(entries) {
            entries.forEach(function(entry) {
                if (entry.isIntersecting) {
                    loadImage(entry.target);
                    observer.unobserve(entry.target);
                }
            });
        }, {rootMargin: "400px"});
        document.querySelectorAll("img[data-asset]").forEach(function(img) {
            observer.observe(img);
        });
    } else {
        document.querySelectorAll("img[data-asset]").forEach(loadImage);
    }
    document.querySelectorAll("a[data-attachment]").forEach(function(link) {
        link.href = "#";
        link.addEventListener("click", function(event) {
            const data = document.getElementById("asset-" + link.dataset.attachment);
            if (!data) {
                event.preventDefault();
                return;
            }
            link.href = "data:application/octet-stream;base64," + data.textContent;
            setTimeout(function() { link.href = "#"; }, 1000);
        });
    });

    function getPageName() {
        let hash = window.location.hash;
        if (!hash || hash === "#") {
            return "index";
        }
        hash = hash.substring(1);
        try {
            hash = decodeURIComponent(hash);
        } catch (error) {
            // デコードできない場合は、そのまま使用する。
        }
        return hash || "index";
    }

    function showPage() {
        const wanted = getPageName();
        let found = false;
        pages.forEach(function (page) {
            const active = page.dataset.page === wanted;
            page.classList.toggle("active", active);
            if (active) {
                found = true;
            }
        });
        if (!found) {
            pages.forEach(function (page) {
                page.classList.toggle(
                    "active",
                    page.dataset.page === "index"
                );
            });
        }
        window.scrollTo(0, 0);
    }

    function showPageByName(wanted) {
        let found = false;
        pages.forEach(function (page) {
            const active = page.dataset.page === wanted;
            page.classList.toggle("active", active);
            if (active) {
                found = true;
            }
        });
        if (!found) {
            pages.forEach(function (page) {
                page.classList.toggle("active", page.dataset.page === "index");
            });
        }
        window.scrollTo(0, 0);
    }

    document.addEventListener("click", function (event) {
        const link = event.target.closest('a[href="#index"], a[href^="#post-"]');
        if (!link) {
            return;
        }
        event.preventDefault();
        const wanted = link.getAttribute("href").substring(1);
        history.pushState({page: wanted}, "");
        showPageByName(wanted);
    });
    window.addEventListener("popstate", function (event) {
        showPageByName(event.state && event.state.page ? event.state.page : "index");
    });
    showPage();
    window.addEventListener("hashchange", showPage);
})();
</script>
</body>
</html>
""")


def build_html(zf):
    validate_zip(zf)
    assets = Assets(zf)
    articles, missing_files, site_title, export_datetime, _ = load_articles(zf, assets)
    if not articles:
        raise SystemExit("変換できる記事がありません。HTMLは保存していません。")
    rewrite_local_article_links(articles)
    used = dict.fromkeys(ref for article in articles for ref in article["refs"])
    asset_reference_count = sum(len(article["refs"]) for article in articles)

    published = sorted(
        (item for item in articles if item["status"] == "publish"),
        key=lambda item: item["published_raw"],
        reverse=True,
    )
    drafts = sorted(
        (item for item in articles if item["status"] == "draft"),
        key=lambda item: item["modified_raw"],
        reverse=True,
    )
    ordered = published + drafts

    draft_index_section = ""
    if drafts:
        draft_index_section = (
            '<section class="index-section">'
            "<h2>下書き</h2>"
            '<ul class="article-index">'
            + make_index_entries(drafts, draft=True)
            + "</ul></section>"
        )

    head, rest = HTML_TEMPLATE.template.split("$article_pages")
    middle, tail = rest.split("$asset_script")
    # 固定テンプレートだけから許可ハッシュを計算する。記事や添付は含めない。
    def csp_hash(fragment, tag):
        body = fragment.split(f"<{tag}>", 1)[1].split(f"</{tag}>", 1)[0]
        return base64.b64encode(hashlib.sha256(body.encode("utf-8")).digest()).decode("ascii")

    tail = Template(tail).substitute()
    head = Template(head).substitute(
        style_hash=csp_hash(head, "style"),
        script_hash=csp_hash(tail, "script"),
        site_title=html.escape(site_title),
        published_count=len(published),
        draft_count=len(drafts),
        published_index=make_index_entries(published),
        draft_index_section=draft_index_section,
    )

    def final_html(stream):
        stream.write(head)
        for i, item in enumerate(ordered):
            previous = ordered[i - 1] if i else None
            following = ordered[i + 1] if i + 1 < len(ordered) else None
            if i:
                stream.write("\n")
            stream.write(make_article_page(item, previous, following))
        stream.write(middle)
        assets.write(stream, used)
        stream.write(tail)

    assets.used = used
    return (
        final_html, published, drafts, missing_files,
        site_title, export_datetime, assets, asset_reference_count,
    )


# =============================================================================
# コマンドライン
# =============================================================================

def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description=(
            "note公式エクスポートZIPを、画像・添付ファイル込みの単一HTMLへ変換します。"
        )
    )
    parser.add_argument(
        "zip_file",
        nargs="?",
        help=(
            "noteエクスポートZIP。省略時は選択画面を開きます。"
        ),
    )
    parser.add_argument(
        "-o",
        "--output",
        help=(
            "出力HTML。省略時はZIPと同じ場所にサイト名と日時を付けて保存します。"
        ),
    )
    parser.add_argument("--version", action="version", version="note ZIP to HTML 1.0.3")
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    if not args.zip_file:
        return run_gui(args.output)
    convert_file(resolve_input_zip(args.zip_file), args.output)
    return 0


def convert_file(zip_file, output):
    """共通変換処理。警告がある場合はTrueを返す。"""
    start = time.perf_counter()
    with ZipFile(zip_file) as zf:
        (writer, published, drafts, missing_files, site_title,
         export_datetime, assets, asset_reference_count) = build_html(zf)
        output_file = choose_output_path(zip_file, output, site_title, export_datetime)
        if output_file.resolve() == zip_file or output_file.suffix.lower() != ".html":
            raise SystemExit("保存先には入力ZIPとは別のHTMLを指定してください。")
        print("HTMLを書き込んでいます...", flush=True)
        write_text_atomic(output_file, writer)

    print("=" * 40)
    print("警告付きで変換完了" if missing_files or assets.warnings else "変換完了")
    print(f"重複記事除外: {assets.duplicates}件")
    for warning in assets.warnings:
        print(f"要確認: {warning}")
    print(f"入力 {zip_file.stat().st_size / 1048576:.2f} MiB / 出力 {output_file.stat().st_size / 1048576:.2f} MiB")
    print(f"処理時間: {time.perf_counter() - start:.2f}秒")
    print("注意: 生成HTMLには下書きや添付も含まれます。共有前に内容をご確認ください。")
    print(f"公開済み: {len(published)}件")
    print(f"下書き:   {len(drafts)}件")
    print(f"出力:     {output_file}")
    unique_asset_count = len(assets.used)
    reused_asset_count = max(0, asset_reference_count - unique_asset_count)
    print(f"画像・添付ファイル参照: {asset_reference_count}件")
    print(f"画像・添付ファイル実データ: {unique_asset_count}件")
    print(f"同一ハッシュ再利用: {reused_asset_count}件")

    if missing_files:
        print("画像または添付ファイルを処理できなかった項目:")
        for title, name in missing_files:
            print(f"- {title}: {name}")
    else:
        print("画像・添付ファイル: HTML内部への埋め込み処理完了")
    return bool(missing_files or assets.warnings)


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="backslashreplace")
    try:
        raise SystemExit(main())
    except (BadZipFile, OSError, ValueError, NotImplementedError, zlib.error, EOFError) as error:
        raise SystemExit(f"変換失敗: {error}")
    except KeyboardInterrupt:
        raise SystemExit("\n中断しました。")
