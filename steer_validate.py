#!/usr/bin/env python3
"""steer_validate.py: One shared, pure, stdlib-only card validation module for every Steer entry point.

Imported by steer_cli.py (operator and workspace agent UIDs, including the read-only shared release),
inbox_sync.py (the gate ingest pre-flight) and desk_d.py (the daemon). It holds every rule the three must agree
on, so the CLI can never pass a card the gate bounces (or the reverse) because one copy drifted:

  - card pre-flight (kind, options, prose options, status-as-question, open-ended questions, escaped newlines,
    wall-of-text context, unrendered media) with PREFLIGHT_FIXES one-line fixes;
  - the 4-axis Risk Strip block (parse_risk_flags, render_risk_block, risk_block_problem);
  - the context budget (CONTEXT_WARN_CHARS soft tip, MAX_CONTEXT_TEXT hard cap matching the deck render cap);
  - credential and URL screening (credential_like, credential_like_with_urls, screen_link_url, LOCAL_PATH_RE,
    FS_PATH_RE / has_filesystem_path, STRIPE_OBJECT_ID_RE for non-secret Stripe object IDs);
  - action_meta limits and validate_action_meta;
  - card code / topic key shapes and the outbound text cap;
  - native raster magic-byte validation (PNG / JPEG / WebP) and the Linear project-link rule.

No imports beyond the Python standard library, no I/O, no config reads: safe to place side by side with
steer_cli.py in any read-only release directory.
"""

from __future__ import annotations

import base64
import binascii
import datetime as dt
import re
import struct
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qsl, unquote, urlsplit

# ---- Shared shapes and caps ----

MAX_OUTBOUND_TEXT = 2000
# What the operator may write in one reply, dump or note. It is delivered whole, in ordered parts, or refused; never
# cut. The PWA (OPERATOR_TEXT_MAX in static/js/ui_helpers.js), the server and the CLI share the number.
MAX_OPERATOR_TEXT = 32_000
MAX_CLOSES_CODES = 10  # Only the first ten --closes targets participate in the transaction.
MAX_SNAPSHOT_BYTES = 2 * 1024 * 1024
# The deck renders at most MAX_CONTEXT_TEXT chars of context; the CLI refuses anything longer instead of
# letting the server truncate it silently, and tips at CONTEXT_WARN_CHARS (cards over it draw free-text replies).
MAX_CONTEXT_TEXT = 4000
CONTEXT_WARN_CHARS = 1600
# Fenced blocks in context: code / JSON / unlabeled fences cap at 1,200 chars (link a PR/doc for long code),
# while explicit copy-ready prose fences (```copy, ```text, ```email, ```draft) allow up to 3,500 chars
# within MAX_CONTEXT_TEXT so copy-ready emails and replies render intact with a 1-tap Copy button.
MAX_CONTEXT_CODE_BLOCK_CHARS = 1200
MAX_CONTEXT_COPY_BLOCK_CHARS = 3500
COPY_PROSE_FENCE_LANGS = frozenset({"copy", "text", "txt", "plain", "email", "draft", "markdown", "md"})
CONTROL_CHAR_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
FORBIDDEN_ATTACHMENT_EXTS = frozenset({".txt", ".md", ".csv"})
LOCAL_PATH_RE = re.compile(r"(?:/home/[A-Za-z0-9._-]+/|/Users/[A-Za-z0-9._-]+/|~/\.local/|/etc/(?:passwd|shadow|sudoers)\b)")
# Real filesystem locations (D72): an absolute path under an OS root, a home-relative (~/, ~user/) or
# dot-relative (./, ../) path, a file: URL, a Windows drive, UNC or backslash path. A web route such as
# "/api/state" or "/start/" and a figure such as "~5/mo" are not paths.
FS_PATH_RE = re.compile(
    r"(?<![\w/~.:-])/(?:home|Users|root|etc|var|tmp|scratch|opt|srv|mnt|run|usr|private|proc|dev|sys|"
    r"Volumes|media|bin|sbin|lib|boot|nix)\b"
    r"|(?<![\w/~])~(?:[A-Za-z_][\w.-]*)?/"
    r"|(?<![\w/.])\.{1,2}/"
    r"|\bfile:/"
    r"|\b[A-Za-z]:[\\/]"
    r"|\\\\[\w.$-]+"
    r"|(?<![\w\\])[\w.-]+\\[\w.-]"
)

TOPIC_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9:._-]{0,63}$")
ROUTINE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
CARD_CODE_RE = re.compile(r"^[A-Z]{1,3}[1-9][0-9]{0,4}$")
UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
# Stripe object IDs that are not secrets (payment method domain, payment method, payment intent, setup intent,
# customer, charge, invoice, subscription and item, price, product, account, webhook endpoint, event, payout,
# transfer, dispute, payment link): one underscore, then 14..32 letters and digits. Secrets and capabilities
# (sk_, rk_, pk_, whsec_, ek_, tok_, cs_, bps_, ac_, rt_, re_, and any *_secret_* client secret) are not listed.
STRIPE_OBJECT_ID_RE = re.compile(r"^(?:pmd|pm|pi|seti|cus|ch|in|sub|si|price|prod|acct|we|evt|po|tr|dp|plink)_[A-Za-z0-9]{14,32}$")


def has_filesystem_path(text: str) -> bool:
    """True when TEXT names a local filesystem location: the one path check `steer done --proof` is written and
    read back with, so a proof the desk accepts is never hidden on read."""
    return bool(text) and bool(LOCAL_PATH_RE.search(text) or FS_PATH_RE.search(text))


def notice_close_error(code: str) -> str:
    return (
        f'a notice never closes an owed item ({code}). While working, use steer ack {code} "<status>" --until <time> --send. '
        f'When finished, use steer done {code} --proof "<what shipped>". For a follow-up, use steer ask or steer action.'
    )


def code_meta_key_sql(prefix: str, code_col: str = "items.code") -> str:
    """SQL for the meta key `<prefix><CODE>` of one items row: THE way a query reads meta by a card's code.

    parked_action:, waiting_ack:, nudge_sent:, fix_resend:, dismissed_waiting:, waiting_closed_by: and catchup_exec:
    name no workspace. Codes match case-insensitively, so a legacy import can leave one code on two rows; the key
    cannot say whose it is then, so this is NULL there and matches nothing: the key applies to neither row. It is
    desk_d.resolve_item_row's rule inside the statement, so it holds before any WHERE, ORDER BY or LIMIT that reads
    the key. `prefix` and `code_col` are literals from the calling code, never input."""
    return (
        f"(CASE WHEN (SELECT COUNT(*) FROM items sc WHERE UPPER(sc.code) = UPPER({code_col})) = 1 "
        f"THEN '{prefix}' || UPPER({code_col}) END)"
    )

# ---- Native raster images & inline videos (image_b64 / video_b64 / inline_media) ----

PNG_SIG = b"\x89PNG\r\n\x1a\n"
JPEG_SIG = b"\xff\xd8\xff"
WEBM_SIG = b"\x1a\x45\xdf\xa3"
MAX_INLINE_IMAGE_BYTES = 3 * 1024 * 1024
# Fits cleanly inside the 8 MiB business gate JSON envelope after base64 (~7.69 MiB) with headroom for text/context.
MAX_INLINE_VIDEO_BYTES = 5 * 1024 * 1024 + 512 * 1024
MAX_INLINE_MEDIA_ITEMS = 4
MAX_INLINE_MEDIA_TOTAL_BYTES = MAX_INLINE_VIDEO_BYTES
ALLOWED_INLINE_IMAGE_MIMES: Dict[str, str] = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
}
ALLOWED_INLINE_VIDEO_MIMES: Dict[str, str] = {
    "video/mp4": ".mp4",
    "video/quicktime": ".mov",
    "video/webm": ".webm",
    "video/x-m4v": ".m4v",
}
ALLOWED_INLINE_MEDIA_MIMES: Dict[str, str] = {
    **ALLOWED_INLINE_IMAGE_MIMES,
    **ALLOWED_INLINE_VIDEO_MIMES,
}

# ---- Card pre-flight (strictly linear O(N) regexes) ----


UNRECOGNIZED_MEDIA_KEYS = ("image_base64", "png_base64", "jpg_base64", "image", "images", "attachments", "diagram")
STATUS_SUBJECT_RE = re.compile(r"^(?:status[ \t]+update|fyi|update|locked[ \t]+in)[ \t]*[:\-–—]", re.IGNORECASE)
ACTION_APPROVAL_RE = re.compile(
    r"\b(?:approve|approval|confirm|revoke|deploy|delete|publish|spend|merge|ship|proceed|authorize|allow"
    r"|push|restart|rotate|enable|disable|sign[- ]off|permission|consent|reply|please)\b",
    re.IGNORECASE,
)
PROSE_OPTION_LINE_A_RE = re.compile(
    r"^(?:[-*•][ \t]+)?(?:\*\*)?option[ \t]+A(?:\*\*)?(?:[ \t]*\([^)\n]{1,40}\))?[ \t]*[:\-–—\)]",
    re.IGNORECASE,
)
PROSE_OPTION_LINE_B_RE = re.compile(
    r"^(?:[-*•][ \t]+)?(?:\*\*)?option[ \t]+B(?:\*\*)?(?:[ \t]*\([^)\n]{1,40}\))?[ \t]*[:\-–—\)]",
    re.IGNORECASE,
)
PROSE_AB_CTA_RE = re.compile(
    r"\b(?:tap|pick|choose|select|reply(?:[ \t]+with)?)[ \t]+(?:option[ \t]+)?A[ \t]*(?:/|or)[ \t]*(?:option[ \t]+)?B\b",
    re.IGNORECASE,
)
OPEN_ENDED_QUESTION_RE = re.compile(
    r"^(?:"
    r"(?:how|what|where|who)[ \t]+(?:should|would|shall)[ \t]+(?:we|i|you|they|our|the|this|it)\b"
    r"|(?:how|what|where|who)[ \t]+do[ \t]+(?:you|we)[ \t]+(?:want|prefer|recommend|think[ \t]+we[ \t]+should)\b"
    r"|which[ \t]+[^?\n]{1,120}\?"
    r")",
    re.IGNORECASE,
)
# Human action checklist disguised as a notice (e.g. "1. Check ... 2. Create ... 3. Wire ..." in body,
# or an imperative directive subject paired with a copy/paste/run handoff instruction).
NOTICE_IMPERATIVE_STEP_RE = re.compile(
    r"^[ \t]*(?:(?:\d{1,2}[\.\)]|step[ \t]+\d{1,2}[ \t]*[:\.\-–—]?)[ \t]+)"
    r"(?:\*\*|__)?(?:please[ \t]+)?(?:"
    r"open|check|confirm|verify|create|add|set[ \t]+up|configure|wire|paste|copy|run|click|tap|"
    r"sign[ \t]+in|log[ \t]+in|install|rotate|generate|grant|invite|enable|disable|upload|"
    r"download|approve|submit|connect|enter|save|restart|re-add|remove|delete|send|share|"
    r"switch|navigate|visit|go[ \t]+to|toggle|revoke|accept|authorize|complete|fill[ \t]+(?:in|out)"
    r")\b",
    re.IGNORECASE,
)
NOTICE_DIRECTIVE_SUBJECT_RE = re.compile(
    r"^(?:please[ \t]+)?(?:paste|copy|run|open|create|rotate|sign[ \t]+in|log[ \t]+in|install|configure|grant|revoke|upload)[ \t]+",
    re.IGNORECASE,
)
NOTICE_HANDOFF_BODY_RE = re.compile(
    r"\b(?:copy[ \t]+(?:the|this)|paste[ \t]+(?:the|this|it)[ \t]+into|"
    r"run[ \t]+(?:this|the)[ \t]+(?:command|prompt)|"
    r"on[ \t]+your[ \t]+(?:phone|laptop|desktop|computer|browser|machine|terminal))\b",
    re.IGNORECASE,
)
# Wall-of-text context guard: strictly linear per-line check outside fenced ``` blocks.

MAX_CONTEXT_HEADING_LINE_CHARS = 160
MAX_CONTEXT_PARAGRAPH_LINE_CHARS = 320
MAX_CONTEXT_BULLET_LINE_CHARS = 420
CONTEXT_URL_RE = re.compile(r"https?://[^\s<>\"'\]\)]+", re.IGNORECASE)
CONTEXT_HEADING_RE = re.compile(r"^#{1,3}[ \t]+")
CONTEXT_BULLET_RE = re.compile(r"^[•\-*][ \t]+")
CONTEXT_QUOTE_RE = re.compile(r"^>[ \t]?")
ESCAPED_NEWLINE_MD_RE = re.compile(r"\\n(?:#{1,3}[ \t]|[•\-*][ \t]|>[ \t]?|\\n)")
# Money typed inside shell double quotes: "$0.74" prints as "bash.74", "$2.58" as ".58", "$4,000" as ",000"
# (bash expands $0 to the shell's name and $1-$9 to nothing). Code fences are skipped (CSS ".85" is fine there).
SHELL_EATEN_DOLLAR_RE = re.compile(
    r"(?<![\w/.$-])-?(?:bash|zsh|dash|sh)\.\d"
    r"|(?:^|(?<=[\s~(]))\.\d{2}(?![\d.%])"
    r"|(?:^|(?<=[\s~(])),\d{3}(?!\d)",
    re.MULTILINE,
)
MILESTONE_REF_RE = re.compile(r"\b(?:milestones?|M[1-9])\b", re.IGNORECASE)
# Body shape (HS584): the body is 2-3 sentences; lists and sections go in context, big catch-ups get a picture.
# Counted forms are the union of what the deck renderers draw as list items or headings (deck_views.py,
# static/js/deck.js, shared/steer_core.js): "-", "*", "+", "•" bullets; any "N." / "N)" ordered item;
# "#".."######" headings; a "**Bold**" line (<= 96 chars, optional colon) as a heading; plus a bare "Label:" line.
BODY_LIST_LINE_RE = re.compile(r"^(?:[-*+•]|\d+[.)])\s+\S")
BODY_SECTION_LABEL_RE = re.compile(r"^(?:#{1,6}\s+\S.*|\*\*[^*]+\*\*:?|[A-Z][^.!?:\n]{0,40}:)$")
BODY_BOLD_HEADING_MAX_CHARS = 96
BODY_MAX_LIST_LINES = 2
CATCHUP_SUBJECT_RE = re.compile(r"(?<![a-z-])catch[- ]?up(?![a-z-])", re.IGNORECASE)
CATCHUP_TOPIC_RE = re.compile(r"^catch-?up(?:[-:_][a-z]+)?$")
CATCHUP_VISUAL_MIN_ITEMS = 4
PREFLIGHT_FIXES = {
    "missing-subject": "add a short 'subject' (the question or headline read first)",
    "invalid-options": "every item in 'options' must be a unique-key {'key':'A','label':'Short choice','recommended':true} "
    "(optional 'detail' string; do not put the letter in 'label' or use 'title'/'summary')",
    "single-option": "a question with one button is an FYI: send kind='notice', or give at least 2 options "
    "(or 0 options for a plain Yes/No question)",
    "prose-options": "do not list Option A/B choices as prose with options=[]: pass structured "
    "options=[{'key':'A','label':'...'},{'key':'B','label':'...'}] for selectable choices, "
    "or use kind='notice' only if purely informational",
    "status-as-question": "status-only updates with no question or approval needed should use "
    "kind='notice' (renders [Got it] instead of [Yes]/[No]); if a decision or approval is needed, "
    "phrase it as a clear question or pass structured options=[...]",
    "action-as-notice": "cards asking the operator to perform human steps should use kind='action' "
    "(steer action --step ... --unblocks ...), which gives numbered steps and Save for later / Done "
    "controls instead of [Got it]; use kind='notice' only for pure FYIs with no operator task",
    "open-ended-question": "open-ended 'how/which/what' questions cannot be answered with [Yes]/[No]: "
    "pass >=2 structured options=[{'key':'A','label':'...','recommended':true},{'key':'B','label':'...'}]",
    "escaped-newlines-context": "context/body contains literal '\\n' characters instead of real line breaks: "
    "pass --context-file /tmp/ctx.md or bash $'...\\n...' so headings and bullets render cleanly",
    "shell-ate-dollars": "a dollar amount lost its '$N' to the shell ($0.74 in double quotes prints as 'bash.74', "
    "$2.58 as '.58', $4,000 as ',000'): put money in --context-file, or in single quotes / $'...', never in "
    "double quotes, and check every amount before you resend",
    "wall-of-text-context": "break up long unbroken lines in 'context': use ## Headings (<=160 chars), - Key: Value bullets, "
    "> quote blocks for draft replies, and blank lines between short paragraphs "
    "(<=320 chars per paragraph line; <=420 chars per bullet/quote)",
    "oversized-code-block": "a fenced block in 'context' exceeds its size cap (1,200 chars for code/unlabeled fences; "
    "3,500 chars for ```copy/```text prose fences within the 4,000-char context cap) and would be stripped on ingest: "
    "tag copy-ready emails or drafts with ```copy (or ```text), or link a PR/doc for long code/JSON",
    "body-holds-sections": "the body is 2-3 plain sentences (what changed, and whether anything needs the operator); "
    "move lists and sections into 'context' under ## headings (## Shipped, ## Moving, ## Next) and name each item "
    "in words, with any card or ticket code only as a trailing label",
    "catchup-needs-visual": "a catch-up with 4 or more items needs a picture: attach a steer-visual Status rollup "
    "(steer visual check + render, then --attach), keeping the text in body and context",
    "missing-project-link": "card references Linear milestones/issues without a Linear project link: "
    "attach the Linear project URL via --link '<Project Name>=https://linear.app/<org>/project/<slug>'",
    "missing-doc-link": "the card is about a document (a Doc, the doc, a Linear doc) but links no document: --link the "
    "document itself, as the operator will read it (--link '<Doc title>=https://linear.app/<org>/document/<slug>'); "
    "a project, issue or pull request link is not the document",
    "missing-context": "questions and decisions need real 'context' (the facts needed to decide, <800 chars)",
    "action-no-options": "action cards use native Done / Save for later / Reply controls — omit 'options'",
    "invalid-action-meta": "action_meta fields must be plain text with no local paths or credentials "
    "(unblocks <=240c, hint <=40c, steps <=12 items each <=220c)",
    "invalid-unicode": "the card JSON holds text that is not valid UTF-8 (an unpaired surrogate escape such as "
    "\\ud800); write plain UTF-8 text",
    "invalid-image": "image_b64/image_mime must be a valid base64-encoded PNG, JPEG, or WebP raster <= 3 MiB "
    "with matching magic bytes (never SVG or HTML)",
    "invalid-video": "video_b64/video_mime must be a valid base64-encoded MP4, MOV, WebM, or M4V video <= 5.5 MiB "
    "with matching container magic bytes",
    "invalid-inline-media": "inline_media must be a list of 1..4 objects {mime, data_b64} (PNG/JPEG/WebP/MP4/MOV/WebM/M4V) "
    "with matching magic bytes and combined decoded size <= 5.5 MiB",
    "unrendered-media": "Steer cannot render image_base64/png_base64/jpg_base64/image/images/attachments/diagram: "
    "send images via 'image_b64'+'image_mime', videos via 'video_b64'+'video_mime', multi-media via 'inline_media' "
    "or gate-verified files listed in 'media', or diagrams via 'diagram_svg'/'diagram_html'",
}

# ---- Credential & URL screening (deterministic, 0 tokens, runs before any routing) ----


CREDENTIAL_KEYWORD_RE = re.compile(
    r"(?im)(?:"
    r"-----BEGIN\s+[A-Z0-9 ]*PRIVATE KEY-----|"
    r"\bbearer\s+[A-Za-z0-9._\-]{12,}|"
    r"(?:postgres(?:ql)?|mysql|redis|mongodb(?:\+srv)?|amqps?)://[^\s:/@]+:[^\s/@]+@|"
    r"(?<![A-Za-z0-9])(?:password|passwd|passphrase|api[\s_-]?key|secret[\s_-]?key|client[\s_-]?secret|"
    r"access[\s_-]?token|refresh[\s_-]?token|auth[\s_-]?token|private[\s_-]?key|"
    r"service[\s_-]?account[\s_-]?token|op_service_account_token)\b[\"'`]?[ \t]*[:=][ \t]*"
    r"(?:\"[ \t]*[^\"\s][^\"\r\n]*\"|'[ \t]*[^'\s][^'\r\n]*'|`[ \t]*[^`\s][^`\r\n]*`|[^\s\"'`,}\]\r\n]+)|"
    r"(?<![A-Za-z0-9])(?:one[\s_-]?time[\s_-]?code|2fa[\s_-]?code|otp[\s_-]?code|totp|recovery[\s_-]?code)\b[\"'`]?"
    r"(?:[ \t]*[:=#][ \t]*|[ \t]+(?:is[ \t]+)?)[\"'`]?(?=[A-Z0-9\-]*\d)[A-Z0-9\-]{5,}|"
    r"(?<![A-Za-z0-9_])(?-i:[A-Z][A-Z0-9_]{1,}(?:KEY|SECRET|TOKEN|PASS|PASSWORD|PASSWD|CREDENTIAL|AUTH|DSN))[\"'`]?"
    r"[ \t]*[:=][ \t]*(?:\"[ \t]*[^\"\s][^\"\r\n]*\"|'[ \t]*[^'\s][^'\r\n]*'|`[ \t]*[^`\s][^`\r\n]*`|[^\s\"'`#,}\]\r\n]+)|"
    r"(?<![A-Za-z0-9])(?:"
    r"sk-(?:ant-|proj-)?[A-Za-z0-9_-]{16,}|"
    r"(?:sk|rk|pk)_(?:live|test)_[A-Za-z0-9]{12,}|whsec_[A-Za-z0-9]{12,}|"
    r"(?:pi|seti|vs)_[A-Za-z0-9]{10,}_secret_[A-Za-z0-9]{10,}|"
    r"gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|"
    r"xox[abposr]-[A-Za-z0-9\-]{16,}|xapp-[A-Za-z0-9\-]{16,}|"
    r"AIza[0-9A-Za-z\-_]{25,}|(?:AKIA|ASIA)[0-9A-Z]{16}|"
    r"ops_[A-Za-z0-9_\-]{20,}|re_[A-Za-z0-9_]{20,}|"
    r"eyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}"
    r")\b)"
)
TOKEN_RUN_RE = re.compile(r"(?<![A-Za-z0-9/._-])([A-Za-z0-9_\-]{24,})(?![A-Za-z0-9/._-])")
# A link can itself be the credential (capability URL, signed URL, token parameter).

LINK_SECRET_PREFIX_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:"
    r"(?:sk|rk|pk)_(?:live|test)_[A-Za-z0-9]{8,}|whsec_[A-Za-z0-9]{8,}|"
    r"(?:pi|seti|vs)_[A-Za-z0-9]{10,}_secret_[A-Za-z0-9]{10,}|"
    r"gh[pousr]_[A-Za-z0-9]{16,}|github_pat_[A-Za-z0-9_]{16,}|glpat-[A-Za-z0-9_-]{16,}|"
    r"lin_(?:api|oauth)_[A-Za-z0-9]{16,}|xox[abposr]-[A-Za-z0-9-]{8,}|xapp-[A-Za-z0-9-]{8,}|"
    r"AIza[0-9A-Za-z_-]{20,}|sk-(?:ant-|proj-)?[A-Za-z0-9_-]{20,}|(?:AKIA|ASIA)[0-9A-Z]{16}|"
    r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"
    r")"
)
LINK_CREDENTIAL_PARAMS = frozenset({
    "token", "access_token", "refresh_token", "id_token", "auth_token", "api_key", "apikey", "api-key", "key",
    "secret", "client_secret", "password", "passwd", "pwd", "pass", "auth", "authorization", "bearer",
    "sig", "signature", "x-amz-signature", "x-amz-security-token", "x-amz-credential", "x-goog-signature",
    "x-goog-credential", "session", "session_id", "sessionid", "sid", "jwt", "cookie", "private_key", "pat",
    "webhook_secret", "signing_secret", "otp", "magic", "magic_link", "invite_token", "reset_token",
})
LINK_CREDENTIAL_PARAM_SUFFIXES = ("_token", "-token", "_secret", "-secret", "_password", "_signature", "_apikey", "_api_key")
LINK_CAPABILITY_SEGMENTS = frozenset({"v"})
# Hosts are plain DNS labels (IDN allowed), an IPv6 literal, and an optional port: no '\\', '%', ';', ',' or other
# separators that a browser and urlsplit could split differently.

LINK_AUTHORITY_RE = re.compile(r"(?:\[[0-9A-Fa-f:.]+\]|(?:[A-Za-z0-9._~-]|[^\x00-\x7f])+)(?::[0-9]{1,5})?")
# Also catches "https:\\\\host\\v\\..." and "https:/host" forms a browser would still open.

URL_IN_TEXT_RE = re.compile(r"https?:[/\\]+[^\s<>\"'`]+", re.IGNORECASE)



def _char_class(ch: str) -> str:
    if ch.isupper():
        return "U"
    if ch.islower():
        return "L"
    if ch.isdigit():
        return "D"
    return "S"


def _looks_like_random_secret(token: str) -> bool:
    if UUID_RE.fullmatch(token) or STRIPE_OBJECT_ID_RE.fullmatch(token):
        return False
    classes = {_char_class(c) for c in token if c.isalnum()}
    if len(classes) < 3:
        return False
    alnum = [c for c in token if c.isalnum()]
    if len(alnum) < 20:
        return False
    switches = sum(1 for a, b in zip(alnum, alnum[1:]) if _char_class(a) != _char_class(b))
    return (switches / (len(alnum) - 1)) >= 0.35


def _fully_unquote(value: str) -> str:
    out = value
    for _ in range(3):
        nxt = unquote(out)
        if nxt == out:
            break
        out = nxt
    return out


def _has_backslash(url: str) -> bool:
    """WHATWG URL parsing turns '\\' into '/' in http(s) URLs; urlsplit does not. Raw or %5C-encoded, any depth."""
    return "\\" in url or "\\" in _fully_unquote(url)


def screen_link_url(url: str) -> Optional[str]:
    """Return a reason when URL carries a credential (capability path, secret prefix, token parameter), else None.

    Checks the parsed and percent-decoded path, query and fragment. Plain anchors such as
    Linear #comment-18d27d25 or GitHub #issuecomment-123 are not parameters and pass.
    A backslash anywhere (raw or encoded) is screened: browsers read https://example.com\\v\\<token> as /v/<token>.
    """
    if _has_backslash(url):
        return "backslash_url"
    try:
        parts = urlsplit(url.replace("\\", "/"))
    except ValueError:
        return "malformed_url"
    if "@" in parts.netloc:
        return "url_userinfo"
    if not LINK_AUTHORITY_RE.fullmatch(parts.netloc):
        return "ambiguous_authority"
    path = _fully_unquote(parts.path).replace("\\", "/")
    query = parts.query
    fragment = parts.fragment
    segs = [sg for sg in path.split("/") if sg]
    for idx, sg in enumerate(segs[:-1]):
        if sg.lower() in LINK_CAPABILITY_SEGMENTS and segs[idx + 1].strip():
            return "capability_path"
    for blob in (path, _fully_unquote(query), _fully_unquote(fragment)):
        if LINK_SECRET_PREFIX_RE.search(blob):
            return "secret_prefix"
    param_sources = [query]
    if "=" in fragment:
        # "#token=..." and "#/route?access_token=..." both carry parameters.
        param_sources.extend([fragment, fragment.split("?", 1)[1] if "?" in fragment else ""])
    for src in param_sources:
        if not src:
            continue
        try:
            pairs = parse_qsl(src, keep_blank_values=True)
        except ValueError:
            return "malformed_url"
        for raw_name, raw_value in pairs:
            name = _fully_unquote(raw_name).strip().lower()
            value = _fully_unquote(raw_value).strip()
            if not value:
                continue
            if name in LINK_CREDENTIAL_PARAMS or name.endswith(LINK_CREDENTIAL_PARAM_SUFFIXES):
                return "credential_parameter"
            if name == "code" and (len(value) >= 16 or _looks_like_random_secret(value)):
                return "credential_parameter"
            if _looks_like_random_secret(value) and len(value) >= 32:
                return "high_entropy_parameter"
    return None


def credential_like(text: str) -> Optional[str]:
    """Return a short reason string if TEXT looks like a credential or secret, else None."""
    if not text:
        return None
    if CREDENTIAL_KEYWORD_RE.search(text):
        return "credential_keyword"
    # Strip URLs before checking random token runs so normal links aren't falsely held
    stripped = re.sub(r"https?://\S+", " ", text)
    for match in TOKEN_RUN_RE.finditer(stripped):
        if _looks_like_random_secret(match.group(1)):
            return "high_entropy_token"
    return None


def credential_like_with_urls(text: str) -> Optional[str]:
    """credential_like plus screen_link_url on every URL in TEXT (operator-originated dumps and replies)."""
    reason = credential_like(text)
    if reason:
        return reason
    for match in URL_IN_TEXT_RE.finditer(text or ""):
        url_reason = screen_link_url(match.group(0).rstrip(".,;:!?)]}"))
        if url_reason:
            return f"credential_url:{url_reason}"
    return None


# ---- action_meta ({unblocks, hint, steps}) for kind='action' cards ----


ACTION_UNBLOCKS_MAX = 240
ACTION_HINT_MAX = 40
ACTION_MAX_STEPS = 12
ACTION_STEP_MAX = 220
ACTION_META_ALLOWED_KEYS = frozenset({"unblocks", "hint", "steps"})



def _clean_action_str(val: Any, *, field: str, max_len: int) -> str:
    if not isinstance(val, str):
        raise ValueError(f"action_meta.{field} must be a string")
    clean = re.sub(r"[\r\n\t]+", " ", CONTROL_CHAR_RE.sub("", val)).strip()
    clean = re.sub(r" {2,}", " ", clean)
    if len(clean) > max_len:
        raise ValueError(f"action_meta.{field} exceeds {max_len} chars")
    if clean and LOCAL_PATH_RE.search(clean):
        raise ValueError(f"action_meta.{field} contains local path")
    if clean and credential_like_with_urls(clean):
        raise ValueError(f"action_meta.{field} contains credential-like material")
    return clean


def validate_action_meta(raw: Any) -> Dict[str, Any]:
    """Strictly validate and normalize action_meta ({unblocks, hint, steps}) for kind='action' cards."""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError("action_meta must be an object")
    extra = set(raw.keys()) - ACTION_META_ALLOWED_KEYS
    if extra:
        raise ValueError("unexpected action_meta keys")
    out: Dict[str, Any] = {}
    if raw.get("unblocks") is not None:
        unblocks = _clean_action_str(raw.get("unblocks"), field="unblocks", max_len=ACTION_UNBLOCKS_MAX)
        if unblocks:
            out["unblocks"] = unblocks
    if raw.get("hint") is not None:
        hint = _clean_action_str(raw.get("hint"), field="hint", max_len=ACTION_HINT_MAX)
        if hint:
            out["hint"] = hint
    if raw.get("steps") is not None:
        raw_steps = raw.get("steps")
        if not isinstance(raw_steps, list):
            raise ValueError("action_meta.steps must be a list")
        if len(raw_steps) > ACTION_MAX_STEPS:
            raise ValueError(f"action_meta.steps exceeds max {ACTION_MAX_STEPS} items")
        clean_steps: List[str] = []
        for entry in raw_steps:
            step = _clean_action_str(entry, field="steps", max_len=ACTION_STEP_MAX)
            if not step:
                raise ValueError("action_meta.steps entries must be non-empty strings")
            clean_steps.append(step)
        if clean_steps:
            out["steps"] = clean_steps
    return out


# ---- Card pre-flight ----


def _has_prose_options(card: Dict[str, Any]) -> bool:
    has_a = False
    has_b = False
    for raw in (card.get("body"), card.get("context")):
        if not raw:
            continue
        for line in str(raw).splitlines():
            stripped = line.lstrip(" \t")
            if not stripped:
                continue
            if not has_a and PROSE_OPTION_LINE_A_RE.match(stripped):
                has_a = True
            elif not has_b and PROSE_OPTION_LINE_B_RE.match(stripped):
                has_b = True
            if has_a and has_b:
                return True
            if PROSE_AB_CTA_RE.search(stripped):
                return True
    return False


def _is_status_only_question(card: Dict[str, Any], subject: str) -> bool:
    subj = subject.strip()
    if not STATUS_SUBJECT_RE.match(subj):
        return False
    body = str(card.get("body") or "").strip()
    ctx = str(card.get("context") or "").strip()
    for text in (subj, body, ctx):
        if "?" in text or ACTION_APPROVAL_RE.search(text):
            return False
    return True


def _clause_is_open_ended(clause: str) -> bool:
    text = clause.strip()
    if "?" not in text:
        return False
    head = text.lstrip(" \t-*•([\"'“‘")
    if OPEN_ENDED_QUESTION_RE.match(head):
        return True
    for sep in (":", "—", "–", " - "):
        idx = head.rfind(sep)
        if idx != -1:
            after = head[idx + len(sep) :].lstrip(" \t\"'“‘")
            if "?" in after and OPEN_ENDED_QUESTION_RE.match(after):
                return True
    return False


def _is_open_ended_question(card: Dict[str, Any], subject: str) -> bool:
    subj = subject.strip()
    if "?" in subj:
        return _clause_is_open_ended(subj)
    body = str(card.get("body") or "").strip()
    if "?" not in body:
        return False
    q_pos = body.rfind("?")
    prefix = body[: q_pos + 1]
    start = 0
    for boundary in ("\n", ".", "!", "?"):
        pos = prefix.rfind(boundary, 0, q_pos)
        if pos + 1 > start:
            start = pos + 1
    return _clause_is_open_ended(prefix[start:])


def _is_action_as_notice(card: Dict[str, Any], subject: str) -> bool:
    """True when a notice card actually gives the operator a human checklist or handoff task."""
    body = str(card.get("body") or "")
    in_code = False
    imperative_steps = 0
    for line in body.splitlines():
        trimmed = line.strip()
        if trimmed.startswith("```"):
            in_code = not in_code
            continue
        if in_code:
            continue
        if NOTICE_IMPERATIVE_STEP_RE.match(line):
            imperative_steps += 1
            if imperative_steps >= 2:
                return True
    if NOTICE_DIRECTIVE_SUBJECT_RE.match(subject.strip()):
        ctx = str(card.get("context") or "")
        if NOTICE_HANDOFF_BODY_RE.search(body) or "```copy" in ctx.lower():
            return True
    return False


# Advisory only: a non-action card that asks the operator to do a hands-on step by hand. One sentence must hold a
# hands-on verb and a hands-on target, and either address the operator ("please", "you need to", "can you") or
# open with the bare verb as an instruction. A bare instruction phrased as a question ("Rotate the token now?") is
# a decision, a request for leave to do the work ("Would you authorize me to rotate the token?") is the agent's own
# step, and one under a status heading (Shipped, Next...) or ending "Key: done" is the agent's own record. A heading
# that names the operator ("Next steps for you") is never a status heading. The warning names the field and line
# only: card text never reaches diagnostics. Every pattern is a bounded alternation, so a check is linear in the text.
_HANDS_ON_VERB = (r"(?:save|paste|store|add|put|enter|create|generate|rotate|revoke|set[ \t]+up|enable|sign[ \t]+in|"
                  r"log[ \t]+in|authori[sz]e|complete|run|install|configure|register|connect|grant|change|update|"
                  r"turn[ \t]+on|copy|upload)")
_HANDS_ON_TARGET_RE = re.compile(
    r"\b(?:api[ \t-]?keys?|tokens?|secrets?|webhooks?|password[ \t]+manager|vault|oauth|"
    r"sign[ \t-]?in|log[ \t-]?in|sudo|dns|billing|dashboard)\b", re.IGNORECASE)
_ADDRESSED_STEP_RE = re.compile(
    r"\b(?:please|you(?:'ll|[ \t]+will)?[ \t]+(?:need|have)[ \t]+to|you[ \t]+(?:must|should)|"
    r"(?:can|could|would)[ \t]+you|need[ \t]+you[ \t]+to)[ \t]+(?:(?:first|then|also|now)[ \t]+)?" + _HANDS_ON_VERB + r"\b",
    re.IGNORECASE)
_BARE_STEP_RE = re.compile(
    r"^(?:[-*•][ \t]+|\d{1,2}[.)][ \t]+|step[ \t]+\d{1,2}[ \t]*[:.\-–—]?[ \t]+)?(?:\*\*|__)?"
    + _HANDS_ON_VERB + r"\b", re.IGNORECASE)
_STATUS_HEADING_RE = re.compile(
    r"\b(?:shipped|moving|next|watch|waiting|done|completed?|finished|landed|merged|fixed|resolved|applied|status|plan|"
    r"changed|why|risks?|notes?|background|history)\b",
    re.IGNORECASE)
_OPERATOR_HEADING_RE = re.compile(
    r"\b(?:you|your|yours|operator|on[ \t]+you|to[ \t-]?do|hands[ \t-]?on|human)\b", re.IGNORECASE)
_AGENT_PERMISSION_RE = re.compile(
    r"\b(?:(?:authori[sz]e|allow|let|permit|approve|want|okay|ok)[ \t]+(?:me|us)|"
    r"(?:shall|should|may|can|could)[ \t]+(?:i|we))\b", re.IGNORECASE)
_STATUS_FACT_RE = re.compile(
    r"^[^:]{1,60}:[ \t]*(?:done|shipped|merged|completed?|fixed|landed|ok|yes|no|pending|waiting|n/?a)\b",
    re.IGNORECASE)
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])[ \t]+")


def _buried_step_sentence(sentence: str, *, status_section: bool) -> bool:
    text = sentence.strip()
    if not text or not _HANDS_ON_TARGET_RE.search(text) or _AGENT_PERMISSION_RE.search(text):
        return False
    if _ADDRESSED_STEP_RE.search(text):
        return True
    if status_section or text.endswith("?") or _STATUS_FACT_RE.match(text.lstrip("-*• \t")):
        return False
    return bool(_BARE_STEP_RE.match(text))


def buried_human_action_tip(card: Dict[str, Any]) -> Optional[str]:
    """Advisory pre-flight tip: a non-action card whose text asks the operator to do a hands-on step (save a token
    or webhook secret to a password manager, sign in, run sudo, change a dashboard setting). Returns the warning
    text, which names the field and line but quotes nothing from the card, or None. Never a refusal: the card
    still sends."""
    if card_kind(card.get("kind")) == "action":
        return None
    for field in ("subject", "body", "context"):
        raw = card.get("title") if field == "subject" and not card.get("subject") else card.get(field)
        in_code, status_section = False, False
        for line_no, line in enumerate(str(raw or "").splitlines(), start=1):
            trimmed = line.strip()
            if trimmed.startswith("```"):
                in_code = not in_code
                continue
            if in_code or trimmed.startswith(">"):
                continue  # code to copy and drafts to approve are not instructions to the operator
            if trimmed.startswith("#"):
                status_section = bool(_STATUS_HEADING_RE.search(trimmed)) and not _OPERATOR_HEADING_RE.search(trimmed)
                continue
            for sentence in _SENTENCE_SPLIT_RE.split(trimmed):
                if _buried_step_sentence(sentence, status_section=status_section):
                    return (f"buried-human-step ({field}, line {line_no}): a sentence asks the operator to do a "
                            "hands-on step; send it as `steer action` with --unblocks and numbered --step items. It "
                            "appears on the deck with Done and Save for later; Save for later parks it in My Actions "
                            "(advisory)")
    return None


def _has_escaped_newlines(card: Dict[str, Any]) -> bool:
    for field in ("context", "body"):
        raw = card.get(field)
        if not raw:
            continue
        text = str(raw)
        if "\\n" not in text:
            continue
        has_real_nl = "\n" in text
        in_code = False
        literal_nl_count = 0
        for raw_line in text.splitlines():
            trimmed = raw_line.strip()
            if trimmed.startswith("```"):
                in_code = not in_code
                continue
            if in_code:
                continue
            if ESCAPED_NEWLINE_MD_RE.search(trimmed):
                return True
            literal_nl_count += trimmed.count("\\n")
        if not has_real_nl and literal_nl_count >= 2:
            return True
    return False


def _has_shell_eaten_dollars(card: Dict[str, Any], subject: str) -> bool:
    """True when operator-facing text shows a dollar amount whose '$N' the shell expanded away."""
    texts = [subject, str(card.get("body") or ""), str(card.get("context") or "")]
    for opt in card.get("options") if isinstance(card.get("options"), list) else []:
        if isinstance(opt, dict):
            texts += [str(opt.get("label") or ""), str(opt.get("detail") or "")]
    meta = card.get("action_meta") if isinstance(card.get("action_meta"), dict) else {}
    steps = meta.get("steps") if isinstance(meta.get("steps"), list) else []
    texts += [str(meta.get("unblocks") or "")] + [str(step) for step in steps]
    return any(shell_ate_dollars(text) for text in texts)


def shell_ate_dollars(text: str) -> bool:
    """True when one text shows a dollar amount whose '$N' the shell expanded away (code fences are skipped;
    copy and text fences hold prose that gets sent, so they are checked)."""
    if "." not in text and "," not in text:
        return False
    lang = None   # None outside a fence, else the open fence's tag
    for line in text.splitlines():
        if line.strip().startswith("```"):
            lang = fenced_block_lang(line) if lang is None else None
            continue
        if (lang is None or lang in COPY_PROSE_FENCE_LANGS) and SHELL_EATEN_DOLLAR_RE.search(line):
            return True
    return False


def _list_and_label_lines(text: str) -> Tuple[int, int]:
    """Count list-item lines and bare section-label lines ("Moving:", "## Next") outside fenced blocks."""
    n_list = n_label = 0
    in_code = False
    for raw_line in str(text or "").splitlines():
        trimmed = raw_line.strip()
        if trimmed.startswith("```"):
            in_code = not in_code
            continue
        if in_code or not trimmed:
            continue
        if BODY_LIST_LINE_RE.match(trimmed):
            n_list += 1
        elif BODY_SECTION_LABEL_RE.match(trimmed) and not (
            trimmed.startswith("**") and len(trimmed) > BODY_BOLD_HEADING_MAX_CHARS
        ):
            n_label += 1
    return n_list, n_label


def _body_holds_sections(card: Dict[str, Any]) -> bool:
    """HS584: a body is 2-3 sentences; lists and sections belong in context under ## headings."""
    n_list, n_label = _list_and_label_lines(str(card.get("body") or ""))
    return n_list > BODY_MAX_LIST_LINES or (n_label >= 2 and n_list >= 2)


def _catchup_needs_visual(card: Dict[str, Any], subject: str, has_media: bool) -> bool:
    """HS584: a big catch-up (several items) reads faster as a Status rollup picture than as text."""
    if has_media:
        return False
    topic = str(card.get("topic_key") or "")
    if not (CATCHUP_SUBJECT_RE.search(subject) or CATCHUP_TOPIC_RE.match(topic)):
        return False
    items = sum(_list_and_label_lines(str(card.get(field) or ""))[0] for field in ("body", "context"))
    return items >= CATCHUP_VISUAL_MIN_ITEMS


def _has_wall_of_text_context(card: Dict[str, Any]) -> bool:
    raw_ctx = card.get("context")
    if not raw_ctx:
        return False
    in_code = False
    for raw_line in str(raw_ctx).splitlines():
        trimmed = raw_line.strip()
        if trimmed.startswith("```"):
            in_code = not in_code
            continue
        if in_code or not trimmed:
            continue
        readable = CONTEXT_URL_RE.sub("https://link", trimmed)
        if CONTEXT_HEADING_RE.match(trimmed):
            if len(readable) > MAX_CONTEXT_HEADING_LINE_CHARS:
                return True
            continue
        if CONTEXT_BULLET_RE.match(trimmed) or CONTEXT_QUOTE_RE.match(trimmed):
            if len(readable) > MAX_CONTEXT_BULLET_LINE_CHARS:
                return True
        elif len(readable) > MAX_CONTEXT_PARAGRAPH_LINE_CHARS:
            return True
    return False


def fenced_block_lang(fence_line: str) -> str:
    """Return the normalized lowercase info tag on an opening ``` fence line, or '' if unlabeled."""
    rest = str(fence_line or "").strip()[3:].strip()
    return rest.split()[0].lower() if rest else ""


def fenced_block_limit(
    lang: str,
    *,
    code_limit: int = MAX_CONTEXT_CODE_BLOCK_CHARS,
    copy_limit: int = MAX_CONTEXT_COPY_BLOCK_CHARS,
) -> int:
    """Max allowed chars for a fenced block in context (copy-ready prose fences get a larger cap)."""
    if str(lang or "").strip().lower() in COPY_PROSE_FENCE_LANGS:
        return copy_limit
    return code_limit


def _has_oversized_code_block(card: Dict[str, Any]) -> bool:
    raw_ctx = card.get("context")
    if not raw_ctx or "```" not in str(raw_ctx):
        return False
    lines = str(raw_ctx).splitlines()
    i = 0
    n_lines = len(lines)
    while i < n_lines:
        line = lines[i]
        if line.strip().startswith("```"):
            lang = fenced_block_lang(line)
            fence_lines = [line]
            i += 1
            while i < n_lines:
                fence_lines.append(lines[i])
                if lines[i].strip().startswith("```"):
                    i += 1
                    break
                i += 1
            if len("\n".join(fence_lines)) > fenced_block_limit(lang):
                return True
            continue
        i += 1
    return False


def card_kind(raw_kind: Any) -> str:
    """Normalize a card kind exactly as DeskDaemon.create_item stores it (missing or unknown -> question)."""
    kind = str(raw_kind or "question").strip().lower()
    if kind in ("fyi", "ack"):
        return "notice"
    return kind if kind in ("question", "approval", "dump", "notice", "action") else "question"


def parse_card_options(raw_options: Any) -> Tuple[List[Dict[str, Any]], bool]:
    """Parse and validate card 'options'; return (valid_options, had_invalid).

    Fail-closed: ANY non-list value, malformed entry, missing/blank key or label,
    invalid recommended/detail type, or duplicate normalized key sets had_invalid=True
    so callers never silently drop or alter decision choices.
    """
    if raw_options is None:
        return [], False
    if not isinstance(raw_options, list):
        return [], True
    options: List[Dict[str, Any]] = []
    seen_keys: set[str] = set()
    had_invalid = False
    for opt in raw_options:
        if not isinstance(opt, dict):
            had_invalid = True
            continue
        key = opt.get("key") or opt.get("id")
        if not isinstance(key, str) or not key.strip():
            had_invalid = True
            continue
        norm_key = key.strip().upper()[:8]
        if not norm_key or norm_key in seen_keys:
            had_invalid = True
            continue
        label = opt.get("label")
        if not isinstance(label, str) or not label.strip() or not isinstance(opt.get("recommended", False), bool):
            had_invalid = True
            continue
        if opt.get("detail") is not None and not isinstance(opt.get("detail"), str):
            had_invalid = True
            continue
        seen_keys.add(norm_key)
        options.append({**opt, "key": key})
    return options, had_invalid



def raster_magic_problem(raw: bytes, mime: str) -> Optional[str]:
    """Return why RAW is not a genuine MIME raster (exact PNG IHDR / JPEG SOI / WebP RIFF magic), else None."""
    if mime == "image/png":
        if len(raw) < 24 or raw[:8] != PNG_SIG or raw[12:16] != b"IHDR":
            return "PNG magic/IHDR signature mismatch"
        w, h = struct.unpack(">II", raw[16:24])
        if not (16 <= w <= 8192 and 16 <= h <= 8192):
            return f"PNG dimensions out of bounds ({w}x{h})"
        return None
    if mime == "image/jpeg":
        if len(raw) < 4 or not raw.startswith(JPEG_SIG):
            return "JPEG magic signature mismatch"
        return None
    if mime == "image/webp":
        if len(raw) < 12 or raw[:4] != b"RIFF" or raw[8:12] != b"WEBP":
            return "WebP magic signature mismatch"
        return None
    return f"unsupported image_mime {mime!r}; allowed: image/png, image/jpeg, image/webp"


def decode_inline_raster_image(card: Dict[str, Any]) -> Optional[Tuple[str, bytes]]:
    """Validate optional native image_b64 + image_mime fields (PNG/JPEG/WebP <= 3 MiB, exact magic bytes).

    Returns (extension, raw bytes), None when the card carries neither field, or raises ValueError.
    A hard 'invalid-image' error in both steer_cli.py and the inbox_sync.py gate.
    """
    raw_b64 = card.get("image_b64")
    raw_mime = card.get("image_mime")
    if raw_b64 is None and raw_mime is None:
        return None
    if not isinstance(raw_b64, str) or not raw_b64.strip() or not isinstance(raw_mime, str) or not raw_mime.strip():
        raise ValueError("image_b64 and image_mime must both be non-empty strings")
    mime = raw_mime.strip().lower()
    ext = ALLOWED_INLINE_IMAGE_MIMES.get(mime)
    if not ext:
        raise ValueError(f"unsupported image_mime {mime!r}; allowed: image/png, image/jpeg, image/webp")
    b64_clean = "".join(raw_b64.split())
    max_b64_len = ((MAX_INLINE_IMAGE_BYTES + 2) // 3) * 4
    if not b64_clean or len(b64_clean) > max_b64_len:
        raise ValueError(f"image_b64 exceeds {MAX_INLINE_IMAGE_BYTES} byte decoded cap")
    try:
        raw = base64.b64decode(b64_clean, validate=True)
    except (ValueError, binascii.Error):
        raise ValueError("image_b64 is not valid base64") from None
    if not raw or len(raw) > MAX_INLINE_IMAGE_BYTES:
        raise ValueError(f"decoded image size out of bounds (max {MAX_INLINE_IMAGE_BYTES} bytes)")
    problem = raster_magic_problem(raw, mime)
    if problem:
        raise ValueError(problem)
    return ext, raw


def _valid_ftyp_box(raw: bytes) -> bool:
    if len(raw) < 12 or raw[4:8] != b"ftyp":
        return False
    box_size = int.from_bytes(raw[0:4], "big")
    if box_size not in (0, 1) and not (12 <= box_size <= len(raw)):
        return False
    return all(32 <= b <= 126 for b in raw[8:12])


def video_magic_problem(raw: bytes, mime: str) -> Optional[str]:
    """Verify container magic header matches declared video MIME type."""
    if mime in ("video/mp4", "video/x-m4v"):
        if not _valid_ftyp_box(raw):
            return "MP4/M4V ISO BMFF ftyp header mismatch"
        return None
    if mime == "video/quicktime":
        if _valid_ftyp_box(raw):
            return None
        if len(raw) >= 12 and raw[4:8] in (b"moov", b"mdat", b"wide", b"free"):
            box_size = int.from_bytes(raw[0:4], "big")
            if box_size in (0, 1) or box_size >= 8:
                return None
        return "QuickTime MOV container header mismatch"
    if mime == "video/webm":
        if len(raw) < 4 or raw[:4] != WEBM_SIG:
            return "WebM EBML header mismatch"
        return None
    return f"unsupported video_mime {mime!r}; allowed: video/mp4, video/quicktime, video/webm, video/x-m4v"


def decode_inline_video(card: Dict[str, Any]) -> Optional[Tuple[str, bytes]]:
    """Validate optional native video_b64 + video_mime fields (MP4/MOV/WebM/M4V <= 5.5 MiB, magic bytes)."""
    raw_b64 = card.get("video_b64")
    raw_mime = card.get("video_mime")
    if raw_b64 is None and raw_mime is None:
        return None
    if not isinstance(raw_b64, str) or not raw_b64.strip() or not isinstance(raw_mime, str) or not raw_mime.strip():
        raise ValueError("video_b64 and video_mime must both be non-empty strings")
    mime = raw_mime.strip().lower()
    ext = ALLOWED_INLINE_VIDEO_MIMES.get(mime)
    if not ext:
        raise ValueError(f"unsupported video_mime {mime!r}; allowed: video/mp4, video/quicktime, video/webm, video/x-m4v")
    b64_clean = "".join(raw_b64.split())
    max_b64_len = ((MAX_INLINE_VIDEO_BYTES + 2) // 3) * 4
    if not b64_clean or len(b64_clean) > max_b64_len:
        raise ValueError(f"video_b64 exceeds {MAX_INLINE_VIDEO_BYTES} byte decoded cap")
    try:
        raw = base64.b64decode(b64_clean, validate=True)
    except (ValueError, binascii.Error):
        raise ValueError("video_b64 is not valid base64") from None
    if not raw or len(raw) > MAX_INLINE_VIDEO_BYTES:
        raise ValueError(f"decoded video size out of bounds (max {MAX_INLINE_VIDEO_BYTES} bytes)")
    problem = video_magic_problem(raw, mime)
    if problem:
        raise ValueError(problem)
    return ext, raw


def decode_inline_media(card: Dict[str, Any]) -> List[Tuple[str, bytes]]:
    """Validate optional inline_media list ([{mime, data_b64}, ...], 1..4 items, total <= 5.5 MiB)."""
    items = card.get("inline_media")
    if items is None:
        return []
    if not isinstance(items, list) or not items or len(items) > MAX_INLINE_MEDIA_ITEMS:
        raise ValueError(f"inline_media must be a non-empty list of at most {MAX_INLINE_MEDIA_ITEMS} items")
    out: List[Tuple[str, bytes]] = []
    total_bytes = 0
    for idx, entry in enumerate(items):
        if not isinstance(entry, dict) or set(entry) != {"mime", "data_b64"}:
            raise ValueError(f"inline_media[{idx}] must have exact keys 'mime' and 'data_b64'")
        raw_mime, raw_b64 = entry["mime"], entry["data_b64"]
        if not isinstance(raw_mime, str) or not raw_mime.strip() or not isinstance(raw_b64, str) or not raw_b64.strip():
            raise ValueError(f"inline_media[{idx}] mime and data_b64 must be non-empty strings")
        mime = raw_mime.strip().lower()
        ext = ALLOWED_INLINE_MEDIA_MIMES.get(mime)
        if not ext:
            raise ValueError(f"inline_media[{idx}] unsupported mime {mime!r}")
        is_video = mime in ALLOWED_INLINE_VIDEO_MIMES
        item_cap = MAX_INLINE_VIDEO_BYTES if is_video else MAX_INLINE_IMAGE_BYTES
        rem_cap = MAX_INLINE_MEDIA_TOTAL_BYTES - total_bytes
        eff_cap = min(item_cap, rem_cap)
        b64_clean = "".join(raw_b64.split())
        if not b64_clean or len(b64_clean) > ((eff_cap + 2) // 3) * 4:
            raise ValueError(f"inline_media[{idx}] exceeds size cap")
        try:
            raw = base64.b64decode(b64_clean, validate=True)
        except (ValueError, binascii.Error):
            raise ValueError(f"inline_media[{idx}] is not valid base64") from None
        if not raw or len(raw) > eff_cap:
            raise ValueError(f"inline_media[{idx}] decoded size out of bounds")
        problem = video_magic_problem(raw, mime) if is_video else raster_magic_problem(raw, mime)
        if problem:
            raise ValueError(f"inline_media[{idx}] {problem}")
        total_bytes += len(raw)
        out.append((ext, raw))
    return out


def decode_all_inline_media(card: Dict[str, Any]) -> List[Tuple[str, bytes]]:
    """Decode and validate image_b64, video_b64, and inline_media together under the shared 5.5 MiB total cap."""
    out: List[Tuple[str, bytes]] = []
    raster = decode_inline_raster_image(card)
    if raster is not None:
        out.append(raster)
    video = decode_inline_video(card)
    if video is not None:
        out.append(video)
    out.extend(decode_inline_media(card))
    if len(out) > MAX_INLINE_MEDIA_ITEMS:
        raise ValueError(f"combined inline media exceeds {MAX_INLINE_MEDIA_ITEMS} items")
    total = sum(len(raw) for _, raw in out)
    if total > MAX_INLINE_MEDIA_TOTAL_BYTES:
        raise ValueError(f"combined inline media exceeds {MAX_INLINE_MEDIA_TOTAL_BYTES} byte cap")
    return out


LINEAR_LINK_HOSTS = frozenset({"linear.app"})
GITHUB_LINK_HOSTS = frozenset({"github.com", "www.github.com"})


def link_path_kind(url: Any) -> Optional[str]:
    """The kind a known tracker host's URL structure gives a link, or None for any other host.

    Linear (linear.app): /<workspace>/project/<slug>... is a project and /<workspace>/issue/<ID>... an issue; any other
    Linear page is a plain link. GitHub (github.com): /<owner>/<repo>/pull/<n> is a pull request and an organisation or
    user board, /orgs|users/<name>/projects/<n>, a project; issues (/<owner>/<repo>/issues/<n>), repositories and every
    other GitHub page are plain links, so a repository or workspace named "project" never decides it, nor does a
    query or fragment. A GitHub issue is not a tracker issue here: a GitHub-only card never needs a project link.
    Any other host is opaque and keeps the kind its sender gave.
    """
    try:
        parts = urlsplit(str(url or "").strip())
        host = (parts.hostname or "").lower()
    except ValueError:
        return None
    segs = [seg for seg in parts.path.split("/") if seg]
    if host in LINEAR_LINK_HOSTS:
        if len(segs) >= 3 and segs[1].lower() in ("project", "issue"):
            return segs[1].lower()
        return "link"
    if host in GITHUB_LINK_HOSTS:
        if len(segs) >= 4 and segs[2].lower() == "pull" and segs[3].isdigit():
            return "pr"
        if len(segs) >= 4 and segs[0].lower() in ("orgs", "users") and segs[2].lower() == "projects" and segs[3].isdigit():
            return "project"
        return "link"
    return None


# A card about a document links the document itself, so the operator reads it where and as it will be presented
# (for example, a review card naming a "Design Doc" carrying only a project and PR link). "Doc" capitalised, or
# "the/this/our doc" and "Linear/Google doc" in any case; plain lowercase "docs" (documentation) is left alone.
DOC_REF_RE = re.compile(
    r"\bDoc\b(?!-)"
    r"|(?i:\b(?:the|this|that|our|her|his|their|your)\s+(?:doc|document)\b(?!-))"
    r"|(?i:\b(?:linear|google|notion|claude|shared)\s+(?:docs?|documents?)\b(?!-))"
)
DOC_LINK_HOSTS = frozenset({"docs.google.com", "drive.google.com", "notion.so", "www.notion.so", "claude.ai"})
DOC_LABEL_RE = re.compile(r"(?i)\b(?:docs?|documents?)\b")


def is_doc_link(lk: Any) -> bool:
    """A link to a document: a Linear /<workspace>/document/<slug> page, a Markdown or PDF file on GitHub, a Google,
    Notion or Claude document, or a link on any other host whose label names a doc. Linear projects and issues,
    GitHub pull requests and every other tracker page are not documents, whatever their label says."""
    if not isinstance(lk, dict):
        return False
    try:
        parts = urlsplit(str(lk.get("url") or "").strip())
        host = (parts.hostname or "").lower()
    except ValueError:
        return False
    segs = [seg for seg in parts.path.split("/") if seg]
    if host in LINEAR_LINK_HOSTS:
        return len(segs) >= 3 and segs[1].lower() == "document"
    if host in GITHUB_LINK_HOSTS:
        return len(segs) >= 5 and segs[2].lower() == "blob" and segs[-1].lower().endswith((".md", ".pdf"))
    if host in DOC_LINK_HOSTS or host.endswith(".notion.site"):
        return True
    return bool(host) and bool(DOC_LABEL_RE.search(str(lk.get("label") or "")))


def missing_doc_link(card: Dict[str, Any], subject: str) -> bool:
    """True when a card's subject or body names a document but none of its links is one (is_doc_link)."""
    if card_kind(card.get("kind")) == "dump":
        return False
    if not DOC_REF_RE.search(f"{subject}\n{card.get('body') or ''}"):
        return False
    links = card.get("links") if isinstance(card.get("links"), list) else []
    return not any(is_doc_link(lk) for lk in links)


def is_project_link(lk: Any) -> bool:
    """A tracker project link. A known tracker route (link_path_kind) wins over a stored kind, so an older row that
    labelled an issue or pull request as a project is read by its route; an opaque URL keeps its sender's kind."""
    if not isinstance(lk, dict):
        return False
    path_kind = link_path_kind(lk.get("url"))
    if path_kind is not None:
        return path_kind == "project"
    return str(lk.get("kind") or "").strip().lower() == "project"


def is_issue_link(lk: Any) -> bool:
    """A tracker issue link, by the same rule as is_project_link."""
    if not isinstance(lk, dict):
        return False
    path_kind = link_path_kind(lk.get("url"))
    if path_kind is not None:
        return path_kind == "issue"
    return str(lk.get("kind") or "").strip().lower() == "issue"


def missing_linear_project_link(subject: str, body: str, context: str, links: List[Dict[str, str]]) -> bool:
    """True when a card links Linear issues and names milestones but carries no Linear project link.

    The gate applies it to a card's final links inside the write transaction (desk_d.create_item with
    enforce_project_link), after workspace enrichment and thread inheritance; the CLI, which cannot see either,
    reports it as a warning, never an error.
    """
    if not links:
        return False
    if any(is_project_link(lk) for lk in links):
        return False
    if not any(is_issue_link(lk) for lk in links):
        return False
    return bool(MILESTONE_REF_RE.search(f"{subject}\n{body}\n{context}"))


# ---- 4-axis Risk Strip (`steer ask --risk`): one canonical `## Risk` block at the top of context ----
# Mirrors shared/steer_core.js parseRiskStrip(): the same axes, values and block shape, so a card the CLI
# writes is the strip both clients draw. Stored as plain context text: readable raw, no schema change.

RISK_AXES: Tuple[Tuple[str, str, Tuple[str, str, str]], ...] = (
    # (key, label, values ordered low -> med -> high)
    ("undo", "Undo", ("easy", "hard", "none")),
    ("blast", "Blast", ("local", "team", "public")),
    ("prod", "Prod", ("no", "staging", "live")),
    ("deps", "Deps", ("none", "few", "many")),
)
RISK_HELP = ", ".join(f"{k}={'|'.join(vals)}" for k, _l, vals in RISK_AXES)
_RISK_HEADING_RE = re.compile(r"^##\s+risk\s*$", re.IGNORECASE)
_RISK_LINE_RE = re.compile(r"^[-*]\s+(undo|blast|prod|deps)\s*:\s*(.*?)\s*$", re.IGNORECASE)


def parse_risk_flags(raw_list: Optional[List[str]]) -> Optional[Dict[str, str]]:
    """Parse repeatable / comma-separated `--risk key=value` flags. All four axes, or a ValueError."""
    if not raw_list:
        return None
    allowed = {k: vals for k, _l, vals in RISK_AXES}
    risk: Dict[str, str] = {}
    for entry in raw_list:
        for tok in str(entry).split(","):
            tok = tok.strip()
            if not tok:
                continue
            key, sep, value = tok.partition("=")
            key, value = key.strip().lower(), value.strip().lower()
            if not sep or not value:
                raise ValueError(f"--risk entries must be key=value ({RISK_HELP})")
            if key not in allowed:
                raise ValueError(f"--risk has an unknown axis ({RISK_HELP})")
            if value not in allowed[key]:
                raise ValueError(f"--risk {key} must be one of {'|'.join(allowed[key])}")
            if key in risk and risk[key] != value:
                raise ValueError(f"--risk sets {key} twice")
            risk[key] = value
    missing = [k for k, _l, _v in RISK_AXES if k not in risk]
    if missing:
        raise ValueError(f"--risk needs all four axes; missing {', '.join(missing)} ({RISK_HELP})")
    return risk


def render_risk_block(risk: Dict[str, str]) -> str:
    """The canonical `## Risk` context block for a parsed --risk dict."""
    return "\n".join(["## Risk"] + [f"- {label}: {risk[key]}" for key, label, _v in RISK_AXES])


def has_risk_heading(context: str) -> bool:
    return any(_RISK_HEADING_RE.match(line.strip()) for line in str(context or "").splitlines())


def risk_block_problem(context: str) -> Optional[str]:
    """Return a one-line error when context holds a `## Risk` block that tries to be the strip but is malformed.

    A `## Risk` section that names none of the four axes is ordinary prose and stays untouched."""
    lines = str(context or "").splitlines()
    allowed = {k: vals for k, _l, vals in RISK_AXES}
    in_code = False
    strips = 0
    for i, line in enumerate(lines):
        if line.strip().startswith("```"):
            in_code = not in_code
            continue
        if in_code or not _RISK_HEADING_RE.match(line.strip()):
            continue
        body: List[str] = []
        for nxt in lines[i + 1:]:
            t = nxt.strip()
            if not t and not body:
                continue
            if not t or t.startswith("#") or t.startswith("```"):
                break
            body.append(t)
        hits = [_RISK_LINE_RE.match(t) for t in body]
        if not any(hits):
            continue
        strips += 1
        if strips > 1:
            return "duplicate-risk-block: context holds more than one ## Risk block; keep one"
        seen: Dict[str, str] = {}
        for t, m in zip(body, hits):
            if not m:
                return f"malformed-risk-block: ## Risk has an unrecognized line; it takes exactly four '- Axis: value' lines ({RISK_HELP})"
            key, value = m.group(1).lower(), m.group(2).lower()
            if key in seen:
                return f"malformed-risk-block: ## Risk names {key} twice"
            if value not in allowed[key]:
                return f"malformed-risk-block: ## Risk {key} must be one of {'|'.join(allowed[key])}"
            seen[key] = value
        missing = [k for k in allowed if k not in seen]
        if missing:
            return f"malformed-risk-block: ## Risk is missing {', '.join(missing)} ({RISK_HELP})"
    return None


def context_budget_problem(context: str) -> Tuple[Optional[str], Optional[str]]:
    """Return (error, tip) for a card's context length against the shared render budget."""
    n = len(context or "")
    if n > MAX_CONTEXT_TEXT:
        return (
            f"context-too-long: context is {n:,} chars (hard cap {MAX_CONTEXT_TEXT:,}, the deck render cap): "
            "move detail to --link or --attach",
            None,
        )
    if n > CONTEXT_WARN_CHARS:
        return (
            None,
            f"tip: context is {n:,} chars (>{CONTEXT_WARN_CHARS:,}); cards over {CONTEXT_WARN_CHARS:,} chars get "
            "free-text replies 70% of the time — move detail to --link or --attach",
        )
    return None, None


def preflight_card_problem(card: Dict[str, Any], subject: str, options: List[Dict[str, Any]], has_media: bool) -> Optional[str]:
    """Return a short reason code when a workspace desk-card is malformed for the deck, else None."""
    if not subject.strip():
        return "missing-subject"
    kind = card_kind(card.get("kind"))
    raw_options = card.get("options")
    if kind in ("question", "approval") and raw_options is not None:
        parsed_opts, had_invalid = parse_card_options(raw_options)
        if had_invalid or len(options) != len(parsed_opts):
            return "invalid-options"
    if kind == "action":
        if raw_options is not None and raw_options != []:
            return "action-no-options"
    if kind == "notice":
        if _is_action_as_notice(card, subject):
            return "action-as-notice"
    if kind == "question":
        # Missing, 'question', 'decision' and unknown kinds all land on the deck as questions.
        if len(options) == 1:
            return "single-option"
        if len(options) == 0:
            if _has_prose_options(card):
                return "prose-options"
            if _is_status_only_question(card, subject):
                return "status-as-question"
            if _is_open_ended_question(card, subject):
                return "open-ended-question"
        if not str(card.get("context") or "").strip():
            return "missing-context"
    if _has_escaped_newlines(card):
        return "escaped-newlines-context"
    if _has_shell_eaten_dollars(card, subject):
        return "shell-ate-dollars"
    if _has_wall_of_text_context(card):
        return "wall-of-text-context"
    if _body_holds_sections(card):
        return "body-holds-sections"
    if _has_oversized_code_block(card):
        return "oversized-code-block"
    if not has_media and any(card.get(key) not in (None, "", [], {}) for key in UNRECOGNIZED_MEDIA_KEYS):
        return "unrendered-media"
    if _catchup_needs_visual(card, subject, has_media):
        return "catchup-needs-visual"
    if missing_doc_link(card, subject):
        return "missing-doc-link"
    return None


# ---- Plain-language lint for silent Working status updates (`steer ack`) ----

_ACK_COMMIT_SHA_RE = re.compile(
    r"(?<![A-Za-z0-9_#-])\b(?=[0-9a-f]{7,40}\b)(?=[0-9a-f]*[0-9])(?=[0-9a-f]*[a-f])[0-9a-f]{7,40}\b"
)
_ACK_CODE_SYNTAX_RE = re.compile(
    r"`[^`]+`"
    r"|\b[a-z][a-z0-9_]*:(?:true|false|null|none)\b"
    r"|(?:<=|>=|!==|===|!=)"
    r"|\b(?:[a-z]+_[a-z0-9_]+|[a-z]+[A-Z][a-zA-Z0-9]*)\s*\("
    r"|\b[A-Za-z_][A-Za-z0-9_]*\(\)"
    r"|\b[A-Za-z0-9_-]+\.(?:py|js|mjs|ts|tsx|jsx|css|sh|rs|sql)\b"
)
_ACK_TEST_COUNTS_RE = re.compile(
    r"\b\d+/\d+\s+(?:[A-Za-z0-9_.-]+\s+)?(?:tests?|passing|passed|ok|green|suites?|unit)\b"
    r"|\b(?:py|python|node|pytest|unittest|herdr)\s+\d+/\d+\b",
    re.IGNORECASE,
)
_ACK_INTERNAL_PLUMBING_RE = re.compile(
    r"\bLane\s+\d+\b"
    r"|\b(?:codex|claude|opus|gemini)\s+lane\b"
    r"|\bt\d+[a-z]?\b"
    r"|\b(?:cherry-pick(?:ed|ing)?|worktree)\b",
    re.IGNORECASE,
)


def ack_plain_language_problems(text: str) -> List[str]:
    """Return short reason tags when an ack status reads like engineering logs instead of plain English."""
    clean = re.sub(r"https?://\S+", " ", str(text or "")).strip()
    if not clean:
        return []
    reasons: List[str] = []
    if _ACK_COMMIT_SHA_RE.search(clean):
        reasons.append("commit-sha")
    if _ACK_CODE_SYNTAX_RE.search(clean):
        reasons.append("code-syntax")
    if _ACK_TEST_COUNTS_RE.search(clean):
        reasons.append("test-counts")
    if _ACK_INTERNAL_PLUMBING_RE.search(clean):
        reasons.append("internal-plumbing")
    return reasons


# ---- Premature close guard (`steer done --proof` / `steer ack --done`) ----

_DONE_ACTIVE_BUILD_RE = re.compile(
    r"\b(?:is|are|still|currently)\s+(?:building|compiling|running|executing|deploying|testing|finishing|rendering|"
    r"syncing|investigating|working\s+on|waiting\s+(?:on|for))\b"
    r"|\b(?:finishing|running|waiting\s+(?:on|for))\s+(?:ci|tests?|build|checks?|deploy|greptile|review|merge|slot)\b"
    r"|\bbuilding\s+in\s+(?:slot|lane)\b",
    re.IGNORECASE,
)
_DONE_IN_PROGRESS_RE = re.compile(
    r"\b(?:in\s+progress|in[- ]flight|underway|work\s+in\s+progress|wip|"
    r"still\s+in\s+(?:ci|review|progress|flight)|"
    r"not\s+(?:yet\s+)?(?:done|finished|merged|shipped|landed))\b",
    re.IGNORECASE,
)
_DONE_KICKOFF_ONLY_RE = re.compile(
    r"\b(?:on\s+it|getting\s+started|starting\s+(?:now|work|on|build|lane)|"
    r"kicked\s+off|kicking\s+off|dispatched\s+(?:lane|build|worker|agent)|"
    r"queued\s+(?:for|to\s+run|behind)|"
    r"will\s+(?:follow\s+up|report\s+back|update\s+when|close\s+when|ship\s+next|land\s+next))\b",
    re.IGNORECASE,
)


def done_in_progress_problems(text: str) -> List[str]:
    """Return short reason tags when a `steer done` proof or `--done` ack describes work still in progress."""
    clean = re.sub(r"https?://\S+", " ", str(text or "")).strip()
    if not clean:
        return []
    reasons: List[str] = []
    if _DONE_ACTIVE_BUILD_RE.search(clean):
        reasons.append("active-build-or-ci")
    if _DONE_IN_PROGRESS_RE.search(clean):
        reasons.append("in-progress")
    if _DONE_KICKOFF_ONLY_RE.search(clean):
        reasons.append("kickoff-only")
    return reasons



# ---- `steer ack <CODE> "..." --until <time>`: a wait with a due time ----

WAIT_UNTIL_MAX_DAYS = 30
WAIT_UNTIL_DEFAULT_HOUR = 9
WAIT_UNTIL_HELP = "an ISO time, or 2h, 45m, 3d, 5pm, tomorrow 9am, Monday, Monday 14:00"
_WAIT_WEEKDAYS = {
    "mon": 0, "monday": 0, "tue": 1, "tues": 1, "tuesday": 1, "wed": 2, "weds": 2, "wednesday": 2,
    "thu": 3, "thur": 3, "thurs": 3, "thursday": 3, "fri": 4, "friday": 4, "sat": 5, "saturday": 5,
    "sun": 6, "sunday": 6,
}
_WAIT_SPAN_RE = re.compile(r"^(?:in\s+)?((?:\d{1,4}\s*(?:m|mins?|minutes?|h|hrs?|hours?|d|days?)\s*){1,3})$")
_WAIT_SPAN_PART_RE = re.compile(r"(\d{1,4})\s*([mhd])")
_WAIT_CLOCK_RE = re.compile(r"^(\d{1,2})(?::(\d{2}))?\s*(am|pm)?$")
_WAIT_DAY_RE = re.compile(r"^(?:(today|tonight|tomorrow)|(?:next\s+)?([a-z]+))(?:\s+(?:at\s+)?(.+))?$")


def _wait_clock(text: str) -> Tuple[int, int]:
    m = _WAIT_CLOCK_RE.fullmatch(text.strip())
    if not m:
        raise ValueError(f"unreadable time of day {text!r}")
    hour, minute, half = int(m.group(1)), int(m.group(2) or 0), m.group(3)
    if half:
        if not 1 <= hour <= 12:
            raise ValueError(f"unreadable time of day {text!r}")
        hour = hour % 12 + (12 if half == "pm" else 0)
    if hour > 23 or minute > 59:
        raise ValueError(f"unreadable time of day {text!r}")
    return hour, minute


def parse_wait_until(text: Any, now: dt.datetime) -> dt.datetime:
    """The due time a `steer ack ... --until <time>` names (see _parse_wait_until). A time Python cannot carry to
    UTC (a year-1 or year-9999 date with an offset) is an ordinary unreadable --until, never an OverflowError."""
    try:
        return _parse_wait_until(text, now)
    except OverflowError:
        raise ValueError(f"--until {text!r} is out of range; use {WAIT_UNTIL_HELP}") from None


def _parse_wait_until(text: Any, now: dt.datetime) -> dt.datetime:
    """The due time a `steer ack ... --until <time>` names, as an aware UTC datetime.

    ``now`` is aware and carries the zone that day names and clock times are read in (the CLI passes a zoneinfo
    zone). A named wall time ("tomorrow 9am", "Monday 14:00", a bare date or local ISO time) uses that zone's rules
    on the due date, so a daylight-saving change in between never moves it; a span ("2h", "3d") is elapsed time.
    A day with no clock time means 09:00; a weekday (whole name or a listed abbreviation) means its next date after
    today; a bare clock time that has passed today means tomorrow. Refused: anything unreadable, not in the future,
    or more than WAIT_UNTIL_MAX_DAYS ahead."""
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    raw = " ".join(str(text or "").split()).lower()
    if not raw or len(raw) > 40 or CONTROL_CHAR_RE.search(raw):
        raise ValueError(f"--until needs {WAIT_UNTIL_HELP}")
    zone = now.tzinfo
    utc_now = now.astimezone(dt.timezone.utc)
    at: Optional[dt.datetime] = None

    def wall(day: dt.date, hour: int, minute: int) -> dt.datetime:
        # Built fresh in the zone, so the offset is the one in force on that date (never carried from today).
        return dt.datetime(day.year, day.month, day.day, hour, minute, tzinfo=zone)

    span = _WAIT_SPAN_RE.fullmatch(raw)
    if span:
        mult = {"m": 60, "h": 3600, "d": 86400}
        at = utc_now + dt.timedelta(seconds=sum(int(n) * mult[u] for n, u in _WAIT_SPAN_PART_RE.findall(span.group(1))))
    elif re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
        at = wall(dt.date.fromisoformat(raw), WAIT_UNTIL_DEFAULT_HOUR, 0)
    elif re.match(r"\d{4}-\d{2}-\d{2}[t ]\d", raw):
        try:
            at = dt.datetime.fromisoformat(raw.upper().replace("Z", "+00:00"))
        except ValueError:
            raise ValueError(f"unreadable --until time {text!r}; use {WAIT_UNTIL_HELP}") from None
        if at.tzinfo is None:
            at = at.replace(tzinfo=zone)
    elif _WAIT_CLOCK_RE.fullmatch(raw) and (":" in raw or raw.endswith(("am", "pm"))):
        hour, minute = _wait_clock(raw)
        at = wall(now.date(), hour, minute)
        if at.astimezone(dt.timezone.utc) <= utc_now:
            at = wall(now.date() + dt.timedelta(days=1), hour, minute)
    else:
        m = _WAIT_DAY_RE.fullmatch(raw)
        if not m or (m.group(2) is not None and m.group(2) not in _WAIT_WEEKDAYS):
            raise ValueError(f"unreadable --until time {text!r}; use {WAIT_UNTIL_HELP}")
        word, wday, clock = m.group(1), m.group(2), m.group(3)
        if word in ("today", "tonight"):
            ahead = 0
            if clock is None:
                raise ValueError(f"--until {word} needs a time, e.g. {word} 5pm")
        elif word == "tomorrow":
            ahead = 1
        else:
            ahead = (_WAIT_WEEKDAYS[wday] - now.weekday() - 1) % 7 + 1
        hour, minute = _wait_clock(clock) if clock else (WAIT_UNTIL_DEFAULT_HOUR, 0)
        at = wall(now.date() + dt.timedelta(days=ahead), hour, minute)
    at = at.astimezone(dt.timezone.utc)
    if at <= utc_now:
        raise ValueError(f"--until {text!r} is not in the future")
    if at - utc_now > dt.timedelta(days=WAIT_UNTIL_MAX_DAYS):
        raise ValueError(f"--until {text!r} is more than {WAIT_UNTIL_MAX_DAYS} days away")
    return at


def delivery_reason(raw: Any) -> str:
    """Expose only fixed diagnostic categories; transport output may contain prompts or secrets."""
    text = str(raw or "").lower()
    if not text:
        return ""
    for needle, reason in (
        ("not found", "terminal not found"), ("not live", "terminal not live"),
        ("timed out", "transport timed out"), ("timeout", "transport timed out"),
        ("busy", "agent busy"), ("state=working", "agent busy"),
        ("state=blocked", "agent blocked"), ("agent is blocked", "agent blocked"),
        ("state=error", "agent errored"), ("agent is error", "agent errored"),
        ("state=offline", "agent offline"), ("agent is offline", "agent offline"),
        ("verification", "target verification failed"),
        ("verify", "target verification failed"), ("mismatch", "target mismatch"),
        ("expired", "delivery expired"), ("stale", "stale delivery claim"),
    ):
        if needle in text:
            return reason
    return "transport error (details withheld)"
