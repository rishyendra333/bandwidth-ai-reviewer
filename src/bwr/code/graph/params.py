"""Optional per-language parameter adapters for the arity check.

Only Python has one: it has no compiler to catch call sites that no longer match a
signature. Languages without an adapter skip the arity check and leave signature
changes to the agent.
"""

from __future__ import annotations


def _text(node, src: bytes) -> str:
    return src[node.start_byte:node.end_byte].decode("utf-8", "replace")


def python_def_params(def_node, src: bytes, is_method: bool) -> dict | None:
    params = def_node.child_by_field_name("parameters")
    if params is None:
        return None
    positional: list[tuple[str, bool]] = []   # (name, has_default)
    kwonly: list[tuple[str, bool]] = []
    star = kwsplat = False
    after_star = False
    for child in params.named_children:
        t = child.type
        if t in ("identifier", "typed_parameter"):
            name = _text(child if t == "identifier" else child.named_children[0], src)
            (kwonly if after_star else positional).append((name, False))
        elif t in ("default_parameter", "typed_default_parameter"):
            name = _text(child.child_by_field_name("name") or child.named_children[0], src)
            (kwonly if after_star else positional).append((name, True))
        elif t == "list_splat_pattern":
            star = after_star = True
        elif t == "dictionary_splat_pattern":
            kwsplat = True
        elif t == "keyword_separator":
            after_star = True
        # positional_separator ("/") doesn't change counting here
    if is_method and positional and positional[0][0] in ("self", "cls"):
        positional = positional[1:]
    return {
        "positional": [n for n, _ in positional],
        "required_positional": [n for n, d in positional if not d],
        "kwonly_required": [n for n, d in kwonly if not d],
        "kwonly": [n for n, _ in kwonly],
        "star": star,
        "kwsplat": kwsplat,
    }


def python_call_args(call_node, src: bytes) -> dict | None:
    args = call_node.child_by_field_name("arguments")
    if args is None or args.type != "argument_list":
        return None
    npos, kw, splat = 0, [], False
    for child in args.named_children:
        if child.type == "keyword_argument":
            name = child.child_by_field_name("name")
            if name is not None:
                kw.append(_text(name, src))
        elif child.type in ("list_splat", "dictionary_splat", "parenthesized_list_splat"):
            splat = True
        elif child.type != "comment":
            npos += 1
    return {"npos": npos, "kw": kw, "splat": splat}


def python_mismatch(params: dict, args: dict) -> str | None:
    """Why this call no longer fits the signature, or None if it fits (or can't be judged)."""
    if args.get("splat"):
        return None
    npos, kw = args["npos"], set(args["kw"])
    positional = params["positional"]
    if not params["star"] and npos > len(positional):
        return f"passes {npos} positional arguments but the function now takes at most {len(positional)}"
    covered = set(positional[:npos]) | kw
    missing = [n for n in params["required_positional"] if n not in covered]
    missing += [n for n in params["kwonly_required"] if n not in kw]
    if missing:
        return "doesn't pass the now-required " + ", ".join(f"`{m}`" for m in missing)
    if not params["kwsplat"]:
        unknown = [k for k in kw if k not in positional and k not in params["kwonly"]]
        if unknown:
            return "passes " + ", ".join(f"`{u}`" for u in unknown) + ", which the function no longer accepts"
    return None


ADAPTERS = {"python": (python_def_params, python_call_args, python_mismatch)}
