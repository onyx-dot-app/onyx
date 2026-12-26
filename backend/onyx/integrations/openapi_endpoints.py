"""Endpoint lines: a view of an OpenAPI document with one line per operation,
``METHOD /path?query1&query2 Name``. Applying lines edits the document: an
operation whose line did not change stays as it was."""

import copy
import hashlib
import json
import re
from collections import Counter
from typing import Any
from urllib.parse import quote, unquote, urljoin, urlsplit, urlunsplit

import yaml
from pydantic import BaseModel

from onyx.server.features.integrations.models import DetectedSignIn
from onyx.tools.tool_implementations.api_app.openapi_parsing import (
    MAX_NESTING_DEPTH,
    OPENAPI_METHODS,
    PATH_PARAM,
    TOOL_HTTP_METHODS,
    InlineBudget,
    check_nesting_depth,
    check_unique_name,
    malformed_label,
    malformed_operations,
    openapi_operations,
    openapi_to_method_spec,
    operation_parameters,
    parse_openapi_document,
    path_items,
)
from onyx.utils.json_pointer import resolve_ref

_PARAM_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_.\-]*")
_QUERY_NAME = re.compile(r"[^\s&?=#]+")
_LINE_ESCAPED = re.compile(r"[\s&?=#%]")


class EndpointLineError(BaseModel):
    line: int
    message: str


class EndpointLinesError(ValueError):
    def __init__(self, errors: list[EndpointLineError]) -> None:
        super().__init__(
            "; ".join(f"Line {error.line + 1}: {error.message}" for error in errors)
        )
        self.errors = errors


def _line_name(operation: dict[str, Any]) -> str:
    return " ".join(
        str(operation.get("summary") or operation.get("description") or "").split()
    )


def _is_query(param: Any) -> bool:
    return (
        isinstance(param, dict)
        and param.get("in") == "query"
        and isinstance(param.get("name"), str)
    )


def _query_names(
    spec: dict[str, Any], path_item: dict[str, Any], operation: dict[str, Any]
) -> list[str]:
    """The query parameters of the operation, with the ones of its path item
    and with references resolved."""
    return [
        param["name"]
        for param in operation_parameters(spec, path_item, operation)
        if _is_query(param)
    ]


def _path_item(spec: dict[str, Any], path: str) -> dict[str, Any]:
    paths = spec.get("paths")
    item = paths.get(path) if isinstance(paths, dict) else None
    return item if isinstance(item, dict) else {}


def _string_param(name: str, location: str) -> dict[str, Any]:
    return {
        "name": name,
        "in": location,
        "required": location == "path",
        "schema": {"type": "string"},
    }


def _operations(spec: dict[str, Any]) -> dict[tuple[str, str], dict[str, Any]]:
    return {
        (str(method).upper(), path): operation
        for path, _, method, operation in openapi_operations(spec)
        if str(method).upper() in TOOL_HTTP_METHODS
    }


def _new_operation_id(method: str, path: str) -> str:
    """Readable, with a hash of the exact method and path: ``/a-b`` and
    ``/a_b`` get different keys, so a new endpoint never takes the key, and so
    the stored policies, of another one."""
    readable = re.sub(r"[^a-z0-9]+", "_", f"{method}_{path}".lower()).strip("_")
    digest = hashlib.sha256(f"{method} {path}".encode()).hexdigest()[:8]
    return f"{readable}_{digest}"


def _remove_operation(paths: dict[str, Any], path: str, method_key: str) -> None:
    """Remove one operation, then its path if no operation is left."""
    item = paths[path]
    del item[method_key]
    if not any(str(key).lower() in OPENAPI_METHODS for key in item):
        del paths[path]


def _remove_operations(spec: dict[str, Any], targets: list[tuple[str, str]]) -> None:
    """Remove each ``(path, method key)`` operation of ``targets``. A local
    ``$ref`` into a removed part, such as a shared parameter at
    ``#/paths/~1b/post/parameters/0``, gets a copy of its target, so a kept
    operation keeps its parameters. Raises ``ValueError`` when the copies
    grow past one ``InlineBudget``, as shared parts that reuse each other
    can grow them exponentially."""
    if not targets:
        return
    paths: dict[str, Any] = spec["paths"]
    before = {
        "paths": {
            path: dict(item) if isinstance(item, dict) else item
            for path, item in paths.items()
        }
    }
    for path, method_key in targets:
        _remove_operation(paths, path, method_key)
    _inline_lost_refs(spec, spec, before, frozenset(), InlineBudget(), 1)


def _spend(budget: InlineBudget, value: Any) -> None:
    """Take the JSON values of ``value`` and the characters of its texts
    from ``budget``."""
    stack = [value]
    while stack:
        node = stack.pop()
        budget.remaining -= 1
        if isinstance(node, str):
            budget.chars -= len(node)
        elif isinstance(node, dict):
            budget.chars -= sum(len(str(key)) for key in node)
            stack.extend(node.values())
        elif isinstance(node, list):
            stack.extend(node)
        if budget.remaining < 0 or budget.chars < 0:
            raise ValueError(
                "The spec is too large: the parts of removed operations that "
                "kept operations use expand too far when Onyx copies them."
            )


def _inline_lost_refs(
    node: Any,
    spec: dict[str, Any],
    before: dict[str, Any],
    open_refs: frozenset[str],
    budget: InlineBudget,
    depth: int,
) -> None:
    if depth > MAX_NESTING_DEPTH:
        raise ValueError("The OpenAPI document is nested too deeply.")
    children = (
        node.items()
        if isinstance(node, dict)
        else enumerate(node)
        if isinstance(node, list)
        else []
    )
    for key, child in list(children):
        refs = open_refs
        # A copy can itself be a reference into another removed part.
        while (
            isinstance(child, dict)
            and isinstance(ref := child.get("$ref"), str)
            and ref.startswith("#/paths/")
            and ref not in refs
            and resolve_ref(spec, child) is child
            and (target := resolve_ref(before, child)) is not child
        ):
            siblings = {k: v for k, v in child.items() if k != "$ref"}
            _spend(budget, target)
            copied = copy.deepcopy(target)
            child = {**copied, **siblings} if isinstance(copied, dict) else copied
            node[key] = child
            refs = refs | {ref}
        _inline_lost_refs(child, spec, before, refs, budget, depth + 1)


def _endpoint_line(
    spec: dict[str, Any], method: str, path: str, operation: dict[str, Any]
) -> str:
    query = [
        _LINE_ESCAPED.sub(lambda m: quote(m.group()), name)
        for name in _query_names(spec, _path_item(spec, path), operation)
    ]
    query_text = f"?{'&'.join(query)}" if query else ""
    return f"{method} {path}{query_text} {_line_name(operation)}"


def endpoint_lines(spec: dict[str, Any]) -> list[str]:
    return [
        _endpoint_line(spec, method, path, operation)
        for (method, path), operation in _operations(spec).items()
    ]


def _parse_line(text: str) -> tuple[str, str, list[str], str]:
    parts = text.split(maxsplit=2)
    method = parts[0].upper() if parts else ""
    if method not in TOOL_HTTP_METHODS:
        raise ValueError(f"Start the line with one of {', '.join(TOOL_HTTP_METHODS)}.")
    if len(parts) < 2 or not parts[1].startswith("/"):
        raise ValueError("Put a path that starts with / after the method.")
    if len(parts) < 3:
        raise ValueError("Put a name after the path.")
    path, _, query_text = parts[1].partition("?")
    if "#" in path:
        raise ValueError("The path must not have a #. Write %23 for a # in a path.")
    unpaired = PATH_PARAM.sub("", path)
    if "{" in unpaired or "}" in unpaired:
        raise ValueError("Each { in the path needs a matching }.")
    path_params = PATH_PARAM.findall(path)
    for param in path_params:
        if not _PARAM_NAME.fullmatch(param):
            raise ValueError(f"'{{{param}}}' is not a valid path parameter.")
    query = query_text.split("&") if query_text else []
    for name in query:
        if not _QUERY_NAME.fullmatch(name):
            raise ValueError(
                f"'{name}' is not a valid query parameter. Write ?a&b, with no values."
            )
    query = [unquote(name) for name in query]
    if len(set(path_params)) != len(path_params) or len(set(query)) != len(query):
        raise ValueError("Each parameter needs a different name.")
    return method, path, query, parts[2].strip()


def _operation(
    spec: dict[str, Any],
    method: str,
    path: str,
    query: list[str],
    name: str,
    old: dict[str, Any] | None,
) -> dict[str, Any]:
    """A new minimal operation, or ``old`` with the name and query of the
    line. A parameter that the spec defines keeps its definition. Raises
    ``ValueError`` when the line leaves out a query parameter of the path
    item."""
    path_item = _path_item(spec, path)
    old_query = None if old is None else _query_names(spec, path_item, old)
    if query != old_query:
        for inherited in _query_names(spec, path_item, {}):
            if inherited not in query:
                raise ValueError(
                    f"Each operation of {path} has ?{inherited}. "
                    "Remove it from the path in the spec."
                )
    if old is None:
        defined = {
            (param.get("name"), param.get("in"))
            for param in operation_parameters(spec, path_item, {})
            if isinstance(param, dict)
        }
        params = [
            _string_param(p, "path")
            for p in PATH_PARAM.findall(path)
            if (p, "path") not in defined
        ]
        params += [
            _string_param(q, "query") for q in query if (q, "query") not in defined
        ]
        operation: dict[str, Any] = {
            "operationId": _new_operation_id(method, path),
            "summary": name,
        }
        if params:
            operation["parameters"] = params
        if method in ("POST", "PUT", "PATCH"):
            operation["requestBody"] = {
                "content": {
                    "application/json": {
                        "schema": {"type": "object", "additionalProperties": True}
                    }
                }
            }
        operation["responses"] = {"200": {"description": "Success"}}
        return operation
    operation = copy.deepcopy(old)
    if name != _line_name(old):
        operation["summary"] = name
    if old_query is not None and query != old_query:
        params = [
            param
            for param in operation.get("parameters") or []
            if not (
                _is_query(resolved := resolve_ref(spec, param))
                and resolved["name"] not in query
            )
        ]
        params += [_string_param(q, "query") for q in query if q not in old_query]
        operation["parameters"] = params
        if not params:
            del operation["parameters"]
    return operation


def _shown_lines(
    spec: dict[str, Any], existing: dict[tuple[str, str], dict[str, Any]]
) -> dict[str, tuple[str, str]]:
    """The operation of each line as shown. A line sent as shown keeps its
    operation as stored, without a parse: a stored operation may have a line
    that does not parse back to it. An operation with malformed parameters has
    no line; a save can still remove it."""
    shown: dict[str, tuple[str, str]] = {}
    for (method, path), operation in existing.items():
        try:
            shown[_endpoint_line(spec, method, path, operation).strip()] = (
                method,
                path,
            )
        except TypeError:
            continue
    return shown


def apply_endpoint_lines(
    document: str | None,
    *,
    title: str,
    description: str | None,
    base_url: str,
    lines: list[str],
) -> str:
    """Apply ``lines`` and ``base_url`` to ``document``, or to a new document
    when it is None. YAML stays YAML. Raises ``EndpointLinesError`` with the
    errors of each line, and ``ValueError`` for a document that is not JSON or
    YAML."""
    original: dict[str, Any] = (
        parse_openapi_document(document)
        if document is not None
        else {
            "openapi": "3.0.3",
            "info": {
                "title": title,
                "description": description or title,
                "version": "1.0.0",
            },
            "paths": {},
        }
    )
    check_nesting_depth(original)
    spec = copy.deepcopy(original)
    existing = _operations(spec)
    shown = _shown_lines(spec, existing)
    errors: list[EndpointLineError] = []
    wanted: dict[tuple[str, str], dict[str, Any]] = {}
    new_lines: dict[tuple[str, str], int] = {}
    for index, text in enumerate(lines):
        if not text.strip():
            continue
        if (key := shown.get(text.strip())) is not None and key not in wanted:
            wanted[key] = existing[key]
            continue
        try:
            method, path, query, name = _parse_line(text)
            key = (method, path)
            if key in wanted:
                raise ValueError(f"Another line already has {method} {path}.")
            spec_paths = spec.get("paths")
            if isinstance(spec_paths, dict) and not isinstance(
                spec_paths.get(path, {}), dict
            ):
                raise ValueError(f"{path} in the spec is not an object.")
            old = existing.get(key)
            try:
                wanted[key] = _operation(spec, method, path, query, name, old)
            except TypeError:
                raise ValueError(
                    f"The parameters of {method} {path} in the spec are not valid."
                ) from None
        except ValueError as e:
            errors.append(EndpointLineError(line=index, message=str(e)))
            continue
        if old is None:
            new_lines[key] = index
    # A removed operation's key keeps its stored policies, so a new endpoint
    # must not take it.
    stored_ids = {
        operation_id
        for *_, operation in openapi_operations(original)
        if isinstance(operation_id := operation.get("operationId"), str)
    }
    for key, index in new_lines.items():
        new_id = wanted[key]["operationId"]
        if new_id in stored_ids:
            errors.append(
                EndpointLineError(
                    line=index,
                    message=f"Another endpoint already has the action key {new_id}.",
                )
            )
    if errors:
        raise EndpointLinesError(sorted(errors, key=lambda error: error.line))

    if not isinstance(spec.get("paths"), dict):
        spec["paths"] = {}
    paths: dict[str, Any] = spec["paths"]
    # Install first: a removal that empties a path drops the parameters of
    # its path item, which a replacing operation can need.
    for (method, path), operation in wanted.items():
        item = paths.setdefault(path, {})
        stored_key = next((key for key in item if str(key).upper() == method), None)
        item[stored_key or method.lower()] = operation
    _remove_operations(
        spec,
        [
            (path, next(key for key in paths[path] if str(key).upper() == method))
            for method, path in existing
            if (method, path) not in wanted
        ],
    )
    servers = spec.get("servers")
    if isinstance(servers, list) and servers and isinstance(servers[0], dict):
        spec["servers"] = [{**servers[0], "url": base_url}]
    else:
        spec["servers"] = [{"url": base_url}]

    if document is None:
        return json.dumps(spec, indent=2)
    if spec == original:
        return document
    return _dump_like(document, spec)


def _dump_like(document: str, spec: dict[str, Any]) -> str:
    """``spec`` as JSON if ``document`` is JSON, else as YAML. JSON on one
    line stays compact, so an edit adds no whitespace."""
    try:
        json.loads(document)
    except json.JSONDecodeError:
        return yaml.safe_dump(spec, sort_keys=False, allow_unicode=True)
    if "\n" not in document.strip():
        return json.dumps(spec, separators=(",", ":"), ensure_ascii=False)
    return json.dumps(spec, indent=2, ensure_ascii=False)


def drop_uncallable_operations(
    document: str, spec: dict[str, Any]
) -> tuple[str, list[str]]:
    """Drop from ``spec``, the parsed ``document``, the operations that no
    tool can call. Returns the document text without them, and one
    ``METHOD /path: reason`` line for each operation it dropped. With nothing
    to drop, the text stays as it was."""
    skipped: list[str] = []
    seen_names: dict[str, str] = {}
    budget = InlineBudget()
    for path, method_name in malformed_operations(spec):
        skipped.append(f"{malformed_label(path, method_name)}: it is not an object")
        if method_name is None:
            del spec["paths"][path]
        else:
            _remove_operation(spec["paths"], path, method_name)
    for path, path_item in path_items(spec):
        if isinstance(path_item, dict) and "$ref" in path_item:
            skipped.append(f"The path item of {path}: its $ref is not supported")
            del path_item["$ref"]
            if not path_item:
                del spec["paths"][path]
    uncallable: list[tuple[str, str]] = []
    for path, path_item, method, operation in openapi_operations(spec):
        try:
            method_spec = openapi_to_method_spec(
                spec, path, path_item, method, operation, budget
            )
            method_spec.validate_spec()
            check_unique_name(method_spec, seen_names)
        except (ValueError, TypeError, KeyError, AttributeError) as e:
            skipped.append(f"{str(method).upper()} {path}: {e}")
            uncallable.append((path, method))
    _remove_operations(spec, uncallable)
    if not skipped:
        return document, []
    return _dump_like(document, spec), skipped


def _key(method: str, path: str) -> str:
    return f"{method.upper()} {path}"


def keep_operations(document: str, keys: list[str], *, max_bytes: int) -> str:
    """``document`` with only the operations of ``keys`` (``METHOD /path``).
    Raises ``ValueError`` for no key or a key that names no operation."""
    spec = parse_openapi_document(document)
    operations = [(path, method) for path, _, method, _ in openapi_operations(spec)]
    kept = set(keys)
    unknown = kept - {_key(str(method), path) for path, method in operations}
    if unknown or not keys:
        raise ValueError(f"Choose operations of the spec, not: {sorted(unknown)}.")
    _remove_operations(
        spec,
        [
            (path, method)
            for path, method in operations
            if _key(str(method), path) not in kept
        ],
    )
    text = _dump_like(document, spec)
    if len(text.encode()) <= max_bytes:
        return text
    # A new dump can be larger than the source, for example JSON that gets
    # indents.
    return json.dumps(spec, separators=(",", ":"), ensure_ascii=False)


# Tried in order under a URL that is not a spec.
SPEC_DISCOVERY_PATHS = "/openapi.json /swagger.json /openapi.yaml /v3/api-docs".split()


def spec_discovery_urls(url: str) -> list[str]:
    u = urlsplit(url)
    base = u.path.rstrip("/")
    if base.lower().endswith((".json", ".yaml", ".yml")):
        return []
    return [
        urlunsplit(u._replace(path=base + p, query="")) for p in SPEC_DISCOVERY_PATHS
    ]


def operation_keys(spec: dict[str, Any]) -> list[str]:
    """The ``METHOD /path`` key of each endpoint line, in the same order."""
    return [_key(method, path) for method, path in _operations(spec)]


def _absolute_url(url: Any, base_url: str | None) -> str | None:
    """``url`` resolved against ``base_url``; None when it is not http(s)."""
    if not url:
        return None
    try:
        resolved = urljoin(base_url or "", str(url))
        scheme = urlsplit(resolved).scheme
    except ValueError:
        return None
    return resolved if scheme in ("http", "https") else None


def _scheme_sign_in(scheme: Any, base_url: str | None) -> DetectedSignIn | None:
    kind = scheme.get("type") if isinstance(scheme, dict) else None
    if kind == "apiKey" and scheme.get("in") == "header" and scheme.get("name"):
        header = {str(scheme["name"]): "{api_key}"}
        return DetectedSignIn(auth_method="api_key", header_template=header)
    if kind == "http" and str(scheme.get("scheme")).lower() == "bearer":
        header = {"Authorization": "Bearer {api_key}"}
        return DetectedSignIn(auth_method="api_key", header_template=header)
    flows = scheme.get("flows") if kind == "oauth2" else None
    code = flows.get("authorizationCode") if isinstance(flows, dict) else None
    if not isinstance(code, dict):
        return None
    authorization_url = _absolute_url(code.get("authorizationUrl"), base_url)
    token_url = _absolute_url(code.get("tokenUrl"), base_url)
    if authorization_url is None or token_url is None:
        return None
    scopes = code.get("scopes")
    return DetectedSignIn(
        auth_method="oauth2",
        authorization_url=authorization_url,
        token_url=token_url,
        scopes=[str(s) for s in scopes] if isinstance(scopes, dict) else [],
    )


# A requirement that only allows no sign-in.
_NO_SIGN_IN = ""


def _met_requirement(
    requirements: list[Any], signs_in: dict[str, DetectedSignIn]
) -> tuple[str, list[str]] | None:
    """The first requirement Onyx can meet: ``_NO_SIGN_IN`` for ``{}`` or no
    requirement, else the name of its one scheme and the scopes it asks for.
    Onyx sends one credential, so a requirement with more schemes is not
    met."""
    if not requirements:
        return _NO_SIGN_IN, []
    for requirement in requirements:
        if requirement == {}:
            return _NO_SIGN_IN, []
        if isinstance(requirement, dict) and len(requirement) == 1:
            ((name, scopes),) = requirement.items()
            if name in signs_in:
                return name, [str(s) for s in scopes] if isinstance(
                    scopes, list
                ) else []
    return None


def _with_scopes(sign_in: DetectedSignIn, scopes: list[str]) -> DetectedSignIn:
    """An OAuth sign-in asks for the scopes of its requirement, not for each
    scope that the flow lists."""
    if sign_in.auth_method != "oauth2":
        return sign_in
    return sign_in.model_copy(update={"scopes": list(dict.fromkeys(scopes))})


def detected_sign_in(
    spec: dict[str, Any], base_url: str | None
) -> DetectedSignIn | None:
    """The sign-in that the ``security`` requirements of the spec ask for:
    the top-level ones, else the most common one of the operations. With no
    requirements, the first ``securitySchemes`` entry that Onyx can sign in
    with. A relative OAuth URL resolves against ``base_url``, the server URL
    of the spec, as OpenAPI says. A relative one with no http(s) base gives
    no sign-in, so the admin enters it."""
    components = spec.get("components")
    schemes = components.get("securitySchemes") if isinstance(components, dict) else {}
    signs_in = {
        str(name): sign_in
        for name, scheme in (schemes.items() if isinstance(schemes, dict) else [])
        if (sign_in := _scheme_sign_in(scheme, base_url)) is not None
    }
    top = spec.get("security")
    if isinstance(top, list) and top:
        met_top = _met_requirement(top, signs_in)
        if met_top is None or not met_top[0]:
            return None
        return _with_scopes(signs_in[met_top[0]], met_top[1])
    declared = [
        operation["security"]
        for operation in _operations(spec).values()
        if isinstance(operation, dict) and isinstance(operation.get("security"), list)
    ]
    if not declared:
        # A top-level `security: []` says the API needs no sign-in.
        return None if top == [] else next(iter(signs_in.values()), None)
    met = [
        found
        for requirements in declared
        if (found := _met_requirement(requirements, signs_in)) is not None
    ]
    counts = Counter(name for name, _ in met)
    if not counts:
        return None
    name = counts.most_common(1)[0][0]
    if not name:
        return None
    # The operations that use the scheme can each ask for other scopes.
    return _with_scopes(
        signs_in[name],
        [scope for met_name, scopes in met if met_name == name for scope in scopes],
    )
