"""Sicherer Auswerter für Formeln virtueller Zähler.

Erlaubt sind nur Zahlen, Variablen, + - * / ** %, Klammern sowie die
Funktionen min, max, abs, round. Es wird bewusst kein eval() genutzt.
"""

from __future__ import annotations

import ast
from collections.abc import Mapping
import operator
import re

_BINOPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.Pow: operator.pow,
    ast.Mod: operator.mod,
}
_UNOPS = {ast.UAdd: operator.pos, ast.USub: operator.neg}
_FUNCS = {"min": min, "max": max, "abs": abs, "round": round}


class FormulaError(ValueError):
    """Formel ungültig oder nicht auswertbar."""


def format_number(value: float) -> str:
    """Zahl für eine Formel schreiben: bis 6 Nachkommastellen, ohne Füllnullen.

    Bewusst nicht ``f"{value:g}"`` – das kürzt auf 6 *signifikante* Stellen und
    würde z. B. 597223.154 zu 597223 runden.
    """
    text = f"{round(value, 6):.6f}".rstrip("0").rstrip(".")
    return text if text not in ("", "-0") else "0"


def variable_name(title: str) -> str:
    """Variablenname aus einem Zählernamen: „Wasser (Haupt)“ -> wasser_haupt."""
    text = title.lower()
    for umlaut, repl in (("ä", "ae"), ("ö", "oe"), ("ü", "ue"), ("ß", "ss")):
        text = text.replace(umlaut, repl)
    slug = re.sub(r"[^a-z0-9]+", "_", text).strip("_")
    # Variablennamen dürfen nicht mit einer Ziffer beginnen
    return slug if slug and not slug[0].isdigit() else f"m_{slug}"


def parse_variables(text: str) -> dict[str, str]:
    """Wandelt 'a=sensor.x' (je Zeile oder mit Komma getrennt) in ein Dict."""
    result: dict[str, str] = {}
    for raw in text.replace(",", "\n").splitlines():
        part = raw.strip()
        if not part:
            continue
        if "=" not in part:
            raise FormulaError(f"Variable ohne '=': {part}")
        name, entity_id = (p.strip() for p in part.split("=", 1))
        if not name.isidentifier() or name in _FUNCS:
            raise FormulaError(f"Ungültiger Variablenname: {name}")
        result[name] = entity_id
    return result


def variables_in(formula: str) -> set[str]:
    """Liefert alle in der Formel verwendeten Variablennamen."""
    tree = _parse(formula)
    return {
        n.id for n in ast.walk(tree) if isinstance(n, ast.Name) and n.id not in _FUNCS
    }


def evaluate(formula: str, values: Mapping[str, float]) -> float:
    """Wertet die Formel mit den gegebenen Variablenwerten aus."""
    return float(_eval(_parse(formula).body, values))


def _parse(formula: str) -> ast.Expression:
    """Formel in einen Syntaxbaum zerlegen; Syntaxfehler als FormulaError."""
    try:
        return ast.parse(formula, mode="eval")
    except SyntaxError as err:
        raise FormulaError(f"Syntaxfehler: {err.msg}") from err


def _eval(node: ast.AST, values: Mapping[str, float]) -> float:
    """Syntaxbaum rekursiv auswerten.

    Erlaubt sind nur Zahlen, Variablen, Grundrechenarten und die Funktionen
    aus ``_FUNCS``. Alles andere (Attribute, Importe, fremde Funktionen, ...)
    wird abgelehnt, damit eine Formel niemals beliebigen Python-Code ausführt.
    """
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return node.value
    if isinstance(node, ast.Name):
        if node.id not in values:
            raise FormulaError(f"Unbekannte Variable: {node.id}")
        return values[node.id]
    if isinstance(node, ast.BinOp) and type(node.op) in _BINOPS:
        try:
            return _BINOPS[type(node.op)](
                _eval(node.left, values), _eval(node.right, values)
            )
        except ZeroDivisionError as err:
            raise FormulaError("Division durch null") from err
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNOPS:
        return _UNOPS[type(node.op)](_eval(node.operand, values))
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in _FUNCS
        and not node.keywords
    ):
        return _FUNCS[node.func.id](*(_eval(a, values) for a in node.args))
    raise FormulaError(f"Nicht erlaubter Ausdruck: {ast.dump(node)[:60]}")
