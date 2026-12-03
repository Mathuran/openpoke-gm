"""Gmail search query parser and evaluator.

Grammar (subset of Gmail's, enough for what LLM agents write):

    expr     := or_expr
    or_expr  := and_expr ( "OR" and_expr )*
    and_expr := unary ( ["AND"] unary )*
    unary    := ( "-" | "NOT" ) unary | primary
    primary  := "(" expr ")" | "{" unary* "}" | term
    term     := op ":" ( value | "(" expr ")" ) | word | "phrase"

`{a b}` is an OR group, `op:(a b)` applies `op` to every bare term inside.
Unknown operators are treated as free text (as Gmail does) and reported.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Callable, List, Optional, Sequence, Set, Union

from dateutil.relativedelta import relativedelta

from .mime import html_to_text
from .models import CATEGORY_ALIASES, Mailbox, Message, address_of

KNOWN_OPS = {
    "from", "to", "cc", "bcc", "deliveredto", "subject", "label", "in", "is", "has",
    "filename", "category", "after", "before", "older", "newer", "older_than",
    "newer_than", "larger", "smaller", "size", "rfc822msgid", "list",
}

_LABEL_SCOPE = {
    "inbox": "INBOX", "sent": "SENT", "draft": "DRAFT", "drafts": "DRAFT", "spam": "SPAM",
    "trash": "TRASH", "starred": "STARRED", "important": "IMPORTANT", "unread": "UNREAD",
    "chat": "CHAT", "chats": "CHAT",
}


# ----------------------------------------------------------------------
# AST
# ----------------------------------------------------------------------
@dataclass
class Term:
    op: Optional[str]
    value: str
    phrase: bool = False


@dataclass
class Not:
    node: "Node"


@dataclass
class And:
    nodes: List["Node"] = field(default_factory=list)


@dataclass
class Or:
    nodes: List["Node"] = field(default_factory=list)


Node = Union[Term, Not, And, Or]


class QueryError(ValueError):
    pass


# ----------------------------------------------------------------------
# Tokenizer
# ----------------------------------------------------------------------
_TOKEN_RE = re.compile(
    r"""
    \s*(?:
        (?P<lparen>\() | (?P<rparen>\)) | (?P<lbrace>\{) | (?P<rbrace>\}) |
        (?P<phrase>"[^"]*"?) |
        (?P<word>[^\s(){}"]+)
    )
    """,
    re.VERBOSE,
)


@dataclass
class _Tok:
    kind: str
    value: str


def tokenize(query: str) -> List[_Tok]:
    tokens: List[_Tok] = []
    pos = 0
    while pos < len(query):
        match = _TOKEN_RE.match(query, pos)
        if not match or match.end() == pos:
            break
        pos = match.end()
        kind = match.lastgroup
        if kind is None:
            continue
        value = match.group(kind)
        if kind == "phrase":
            value = value.strip('"')
        tokens.append(_Tok(kind, value))
    return tokens


# ----------------------------------------------------------------------
# Parser
# ----------------------------------------------------------------------
class _Parser:
    def __init__(self, tokens: List[_Tok]) -> None:
        self.tokens = tokens
        self.pos = 0

    def peek(self) -> Optional[_Tok]:
        return self.tokens[self.pos] if self.pos < len(self.tokens) else None

    def take(self) -> _Tok:
        tok = self.tokens[self.pos]
        self.pos += 1
        return tok

    def parse(self) -> Node:
        node = self.parse_or(default_op=None, stop={"rparen"})
        while self.peek() is not None:  # stray ')' etc: skip and keep going
            self.take()
        return node

    def parse_or(self, default_op: Optional[str], stop: Set[str]) -> Node:
        nodes = [self.parse_and(default_op, stop)]
        while (tok := self.peek()) and tok.kind == "word" and tok.value == "OR":
            self.take()
            nodes.append(self.parse_and(default_op, stop))
        nodes = [n for n in nodes if not _is_empty(n)]
        return nodes[0] if len(nodes) == 1 else Or(nodes)

    def parse_and(self, default_op: Optional[str], stop: Set[str]) -> Node:
        nodes: List[Node] = []
        while (tok := self.peek()) is not None:
            if tok.kind in stop or (tok.kind == "word" and tok.value == "OR"):
                break
            if tok.kind == "word" and tok.value == "AND":
                self.take()
                continue
            node = self.parse_unary(default_op, stop)
            if node is not None:
                nodes.append(node)
        return nodes[0] if len(nodes) == 1 else And(nodes)

    def parse_unary(self, default_op: Optional[str], stop: Set[str]) -> Optional[Node]:
        tok = self.peek()
        if tok is None:
            return None
        if tok.kind == "word" and tok.value == "NOT":
            self.take()
            inner = self.parse_unary(default_op, stop)
            return Not(inner) if inner is not None else None
        if tok.kind == "word" and tok.value.startswith("-") and len(tok.value) > 1:
            self.take()
            self.tokens.insert(self.pos, _Tok("word", tok.value[1:]))
            inner = self.parse_unary(default_op, stop)
            return Not(inner) if inner is not None else None
        if tok.kind == "word" and tok.value == "-":
            self.take()
            inner = self.parse_unary(default_op, stop)
            return Not(inner) if inner is not None else None
        return self.parse_primary(default_op, stop)

    def parse_primary(self, default_op: Optional[str], stop: Set[str]) -> Optional[Node]:
        tok = self.take()
        if tok.kind == "lparen":
            node = self.parse_or(default_op, {"rparen"})
            if (nxt := self.peek()) and nxt.kind == "rparen":
                self.take()
            return node
        if tok.kind == "lbrace":
            nodes: List[Node] = []
            while (nxt := self.peek()) and nxt.kind != "rbrace":
                inner = self.parse_unary(default_op, {"rbrace"})
                if inner is not None:
                    nodes.append(inner)
            if self.peek():
                self.take()
            return Or(nodes)
        if tok.kind in ("rparen", "rbrace"):
            return None
        if tok.kind == "phrase":
            return Term(default_op, tok.value, phrase=True)

        word = tok.value
        if ":" in word and not word.startswith(":"):
            op, _, value = word.partition(":")
            op_lower = op.lower()
            if op_lower in KNOWN_OPS:
                if value:
                    return Term(op_lower, value)
                nxt = self.peek()
                if nxt and nxt.kind == "phrase":
                    self.take()
                    return Term(op_lower, nxt.value, phrase=True)
                if nxt and nxt.kind in ("lparen", "lbrace"):
                    self.take()
                    closing = "rparen" if nxt.kind == "lparen" else "rbrace"
                    inner = self.parse_or(op_lower, {closing}) if closing == "rparen" else self._brace_group(op_lower)
                    if (end := self.peek()) and end.kind == closing:
                        self.take()
                    return inner
                return Term(None, word)
            return Term(None, word)  # unknown operator -> free text
        return Term(default_op, word)

    def _brace_group(self, op: str) -> Node:
        nodes: List[Node] = []
        while (nxt := self.peek()) and nxt.kind != "rbrace":
            inner = self.parse_unary(op, {"rbrace"})
            if inner is not None:
                nodes.append(inner)
        return Or(nodes)


def _is_empty(node: Node) -> bool:
    return isinstance(node, (And, Or)) and not node.nodes


def parse_query(query: Optional[str]) -> Node:
    return _Parser(tokenize(query or "")).parse()


def unknown_operators(query: Optional[str]) -> List[str]:
    """Operators in the query that Gmail would treat as plain text."""

    found = []
    for tok in tokenize(query or ""):
        if tok.kind == "word" and ":" in tok.value and not tok.value.startswith(("http:", "https:")):
            op = tok.value.lstrip("-").split(":", 1)[0].lower()
            if op and op not in KNOWN_OPS:
                found.append(op)
    return found


def mentions_spam_or_trash(node: Node) -> bool:
    """True when the query explicitly scopes to spam/trash/anywhere (disables default exclusion)."""

    if isinstance(node, Term):
        return node.op in ("in", "label") and node.value.lower() in ("spam", "trash", "anywhere")
    if isinstance(node, Not):
        return False
    return any(mentions_spam_or_trash(n) for n in node.nodes)


# ----------------------------------------------------------------------
# Evaluation
# ----------------------------------------------------------------------
@dataclass
class EvalContext:
    mailbox: Mailbox
    now: datetime


def matches(node: Node, message: Message, ctx: EvalContext) -> bool:
    if isinstance(node, And):
        return all(matches(n, message, ctx) for n in node.nodes)
    if isinstance(node, Or):
        return any(matches(n, message, ctx) for n in node.nodes) if node.nodes else True
    if isinstance(node, Not):
        return not matches(node.node, message, ctx)
    return _match_term(node, message, ctx)


def _text_matches(haystack: str, needle: str, phrase: bool) -> bool:
    haystack_l = haystack.lower()
    needle_l = re.sub(r"\s+", " ", needle.strip().lower())
    if not needle_l:
        return True
    if phrase or not re.fullmatch(r"\w+", needle_l):
        return needle_l in re.sub(r"\s+", " ", haystack_l)
    return re.search(rf"(?<!\w){re.escape(needle_l)}(?!\w)", haystack_l) is not None


def _addresses_match(values: Sequence[str], needle: str, ctx: EvalContext) -> bool:
    needle_l = needle.lower()
    if needle_l == "me":
        return any(address_of(v) == ctx.mailbox.email for v in values)
    return any(needle_l in v.lower() for v in values)


def _full_text(message: Message) -> str:
    body = message.text or ""
    if message.html:
        body += "\n" + html_to_text(message.html)
    return "\n".join(
        [
            message.subject,
            body,
            message.sender,
            " ".join(message.to),
            " ".join(message.cc),
            " ".join(a.filename for a in message.attachments),
        ]
    )


def _label_id_for(name: str, mailbox: Mailbox) -> Optional[str]:
    lowered = name.lower()
    if lowered in _LABEL_SCOPE:
        return _LABEL_SCOPE[lowered]
    if name.upper() in mailbox.labels:
        return name.upper()
    if lowered in CATEGORY_ALIASES:
        return CATEGORY_ALIASES[lowered]
    normalized = re.sub(r"[\s/]+", "-", lowered)
    for label in mailbox.labels.values():
        if re.sub(r"[\s/]+", "-", label.name.lower()) == normalized or label.id.lower() == lowered:
            return label.id
    return None


def _parse_date(value: str) -> Optional[datetime]:
    value = value.strip()
    if re.fullmatch(r"\d{9,}", value):
        return datetime.fromtimestamp(int(value), tz=timezone.utc)
    match = re.fullmatch(r"(\d{4})[/-](\d{1,2})[/-](\d{1,2})", value)
    if match:
        year, month, day = (int(g) for g in match.groups())
        try:
            return datetime(year, month, day, tzinfo=timezone.utc)
        except ValueError:
            return None
    return None


def _parse_relative(value: str) -> Optional[Callable[[datetime], datetime]]:
    """Gmail's older_than/newer_than units: d (days), m (MONTHS), y (years). 'h' is accepted too."""

    match = re.fullmatch(r"(\d+)([dmyh])", value.strip().lower())
    if not match:
        return None
    amount, unit = int(match.group(1)), match.group(2)
    if unit == "d":
        return lambda now: now - timedelta(days=amount)
    if unit == "h":
        return lambda now: now - timedelta(hours=amount)
    if unit == "m":
        return lambda now: now - relativedelta(months=amount)
    return lambda now: now - relativedelta(years=amount)


def _parse_size(value: str) -> Optional[int]:
    match = re.fullmatch(r"(\d+)([kKmM]?)", value.strip())
    if not match:
        return None
    amount, unit = int(match.group(1)), match.group(2).lower()
    return amount * (1024 if unit == "k" else 1024 * 1024 if unit == "m" else 1)


def _message_size(message: Message) -> int:
    from .mime import size_estimate  # local import avoids building MIME unless needed

    return size_estimate(message)


def _match_term(term: Term, message: Message, ctx: EvalContext) -> bool:
    op, value = term.op, term.value
    if op is None:
        return _text_matches(_full_text(message), value, term.phrase)
    if op == "from":
        return _addresses_match([message.sender], value, ctx)
    if op in ("to", "deliveredto"):
        return _addresses_match(message.to, value, ctx)
    if op == "cc":
        return _addresses_match(message.cc, value, ctx)
    if op == "bcc":
        return _addresses_match(message.bcc, value, ctx)
    if op == "subject":
        return _text_matches(message.subject, value, term.phrase)
    if op in ("label", "in"):
        if value.lower() == "anywhere":
            return True
        label_id = _label_id_for(value, ctx.mailbox)
        return label_id is not None and message.has_label(label_id)
    if op == "is":
        lowered = value.lower()
        if lowered == "read":
            return not message.has_label("UNREAD")
        if lowered in _LABEL_SCOPE:
            return message.has_label(_LABEL_SCOPE[lowered])
        return False  # snoozed, muted, chat, ... are not modelled
    if op == "has":
        lowered = value.lower()
        if lowered == "attachment":
            return bool(message.attachments)
        if lowered == "userlabels":
            return any(l.startswith("Label_") for l in message.label_ids)
        if lowered == "nouserlabels":
            return not any(l.startswith("Label_") for l in message.label_ids)
        if lowered in ("drive", "document", "spreadsheet", "presentation", "youtube"):
            return False
        return False
    if op == "filename":
        needle = value.lower()
        return any(
            needle in a.filename.lower() or a.filename.lower().endswith("." + needle)
            for a in message.attachments
        )
    if op == "category":
        label_id = CATEGORY_ALIASES.get(value.lower())
        return label_id is not None and message.has_label(label_id)
    if op in ("after", "newer"):
        moment = _parse_date(value)
        return moment is not None and message.internal_date >= moment
    if op in ("before", "older"):
        moment = _parse_date(value)
        return moment is not None and message.internal_date < moment
    if op in ("newer_than", "older_than"):
        cutoff_fn = _parse_relative(value)
        if cutoff_fn is None:
            return False
        cutoff = cutoff_fn(ctx.now)
        return message.internal_date >= cutoff if op == "newer_than" else message.internal_date < cutoff
    if op in ("larger", "size", "smaller"):
        limit = _parse_size(value)
        if limit is None:
            return False
        size = _message_size(message)
        return size < limit if op == "smaller" else size >= limit
    if op == "rfc822msgid":
        return message.rfc822_id.strip("<>").lower() == value.strip("<>").lower()
    if op == "list":
        return value.lower() in message.extra_headers.get("List-Id", "").lower()
    return _text_matches(_full_text(message), f"{op}:{value}", True)


def search(
    mailbox: Mailbox,
    query: Optional[str],
    *,
    now: datetime,
    label_ids: Optional[Sequence[str]] = None,
    include_spam_trash: bool = False,
) -> List[Message]:
    """Return matching messages, newest first (Gmail's messages.list order)."""

    node = parse_query(query)
    ctx = EvalContext(mailbox=mailbox, now=now)
    exclude_spam_trash = not include_spam_trash and not mentions_spam_or_trash(node)
    results = []
    for message in mailbox.messages.values():
        if exclude_spam_trash and (message.has_label("SPAM") or message.has_label("TRASH")):
            continue
        if label_ids and not all(message.has_label(lid) for lid in label_ids):
            continue
        if matches(node, message, ctx):
            results.append(message)
    results.sort(key=lambda m: (m.internal_date, m.id), reverse=True)
    return results


__all__ = [
    "And",
    "EvalContext",
    "KNOWN_OPS",
    "Not",
    "Or",
    "QueryError",
    "Term",
    "matches",
    "mentions_spam_or_trash",
    "parse_query",
    "search",
    "tokenize",
    "unknown_operators",
]
