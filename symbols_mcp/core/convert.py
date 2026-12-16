"""Platform JSON conversion: DOMQL source → the data `save_changes` takes."""

import json
import re

# ---------------------------------------------------------------------------
# JS source → JSON conversion helpers (mirrors @symbo.ls/frank pipeline)
# ---------------------------------------------------------------------------

# Data sections that the platform stores
_DATA_KEYS = ("components", "pages", "snippets", "functions", "methods",
              "designSystem", "state", "dependencies", "files", "config")

# Sections that get auto-generated schema entries
_CODE_SECTIONS = {"components", "pages", "functions", "methods", "snippets"}


def _parse_js_to_json(source_code: str) -> dict:
    """Parse DOMQL JavaScript source into platform JSON format.

    Handles export const/default statements and converts JS object literals
    to Python dicts. Functions are stringified as the platform expects.

    This mirrors what @symbo.ls/frank toJSON does: parse source files into
    a structured JSON object with components, pages, designSystem, etc.
    """
    result: dict = {}

    # Strip import statements (DOMQL doesn't use imports between files)
    code = re.sub(r"^\s*import\s+.*$", "", source_code, flags=re.MULTILINE)

    # Try to parse as JSON directly first (already converted)
    stripped = code.strip()
    if stripped.startswith("{"):
        try:
            return json.loads(stripped)
        except json.JSONDecodeError:
            pass

    # Extract named exports: export const Name = { ... }
    # We find the name and capture everything after the = as raw JS
    export_pattern = re.compile(
        r"export\s+const\s+(\w+)\s*=\s*",
        re.MULTILINE,
    )

    matches = list(export_pattern.finditer(code))
    for i, m in enumerate(matches):
        name = m.group(1)
        start = m.end()
        # Find the matching closing brace by counting depth
        end = _find_object_end(code, start)
        if end == -1:
            continue
        raw_obj = code[start:end]
        result[name] = raw_obj.strip()

    # Extract default export: export default { ... }
    default_match = re.search(r"export\s+default\s+", code)
    if default_match and not matches:
        start = default_match.end()
        end = _find_object_end(code, start)
        if end != -1:
            raw_obj = code[start:end].strip()
            result["__default__"] = raw_obj

    return result


def _find_object_end(code: str, start: int) -> int:
    """Find the end position of a JS object/array literal starting at `start`."""
    if start >= len(code):
        return -1

    # Skip whitespace to find opening brace/bracket
    i = start
    while i < len(code) and code[i] in " \t\n\r":
        i += 1

    if i >= len(code) or code[i] not in "{[":
        return -1

    opener = code[i]
    closer = "}" if opener == "{" else "]"
    depth = 1
    i += 1
    in_string = None
    in_template = False
    escaped = False

    while i < len(code) and depth > 0:
        ch = code[i]

        if escaped:
            escaped = False
            i += 1
            continue

        if ch == "\\":
            escaped = True
            i += 1
            continue

        if in_string:
            if ch == in_string:
                in_string = None
            i += 1
            continue

        if in_template:
            if ch == "`":
                in_template = False
            i += 1
            continue

        if ch in ("'", '"'):
            in_string = ch
        elif ch == "`":
            in_template = True
        elif ch == opener:
            depth += 1
        elif ch == closer:
            depth -= 1

        i += 1

    return i if depth == 0 else -1


def _js_obj_to_json(raw_js: str) -> str | dict:
    """Best-effort convert a JS object literal string to JSON-compatible format.

    Handles: unquoted keys, trailing commas, single quotes, arrow functions (stringified),
    template literals, shorthand methods.
    """
    s = raw_js.strip()

    # Stringify function values: (args) => { ... } or function(...) { ... }
    # Replace with their string representation
    s = _stringify_functions_in_js(s)

    # Convert single quotes to double quotes (outside of already-double-quoted strings)
    s = _normalize_quotes(s)

    # Quote unquoted keys: { foo: ... } → { "foo": ... }
    s = re.sub(
        r'(?<=[\{,\n])\s*([a-zA-Z_$][\w$]*)\s*:',
        lambda m: f' "{m.group(1)}":',
        s,
    )
    # Also handle @-prefixed keys (breakpoints like @mobileL)
    s = re.sub(
        r'(?<=[\{,\n])\s*(@[\w$]+)\s*:',
        lambda m: f' "{m.group(1)}":',
        s,
    )

    # Remove trailing commas before } or ]
    s = re.sub(r",\s*([}\]])", r"\1", s)

    # Try parsing
    try:
        return json.loads(s)
    except json.JSONDecodeError:
        # Return as raw string if we can't parse
        return s


def _stringify_functions_in_js(code: str) -> str:
    """Find arrow functions and regular functions in JS and replace with their string form."""
    result = []
    i = 0
    while i < len(code):
        # Check for arrow function patterns: (...) => or word =>
        arrow_match = re.match(
            r'(\([^)]*\)\s*=>|\w+\s*=>)\s*',
            code[i:],
        )
        # Check for function keyword
        func_match = re.match(r'function\s*\w*\s*\(', code[i:])

        if arrow_match and _is_value_position(code, i):
            fn_start = i
            fn_end = _find_function_end(code, i, is_arrow=True)
            if fn_end > i:
                fn_body = code[fn_start:fn_end].strip()
                result.append(json.dumps(fn_body))
                i = fn_end
                continue

        if func_match and _is_value_position(code, i):
            fn_start = i
            fn_end = _find_function_end(code, i, is_arrow=False)
            if fn_end > i:
                fn_body = code[fn_start:fn_end].strip()
                result.append(json.dumps(fn_body))
                i = fn_end
                continue

        result.append(code[i])
        i += 1

    return "".join(result)


def _is_value_position(code: str, pos: int) -> bool:
    """Check if position is in a value context (after : or = or , or [ )."""
    j = pos - 1
    while j >= 0 and code[j] in " \t\n\r":
        j -= 1
    return j >= 0 and code[j] in ":=,["


def _find_function_end(code: str, start: int, is_arrow: bool) -> int:
    """Find end of a function expression."""
    i = start
    # Skip to arrow or opening brace
    if is_arrow:
        arrow_pos = code.find("=>", i)
        if arrow_pos == -1:
            return -1
        i = arrow_pos + 2
        # Skip whitespace
        while i < len(code) and code[i] in " \t\n\r":
            i += 1
        if i < len(code) and code[i] == "{":
            return _find_object_end(code, i)
        # Single expression arrow: find end (next comma or closing brace at same depth)
        depth = 0
        while i < len(code):
            ch = code[i]
            if ch in "({[":
                depth += 1
            elif ch in ")}]":
                if depth == 0:
                    return i
                depth -= 1
            elif ch == "," and depth == 0:
                return i
            i += 1
        return i
    else:
        # function(...) { ... } — find opening brace then match it
        brace = code.find("{", i)
        if brace == -1:
            return -1
        return _find_object_end(code, brace)


def _normalize_quotes(s: str) -> str:
    """Convert single-quoted strings to double-quoted strings."""
    result = []
    i = 0
    while i < len(s):
        if s[i] == "'":
            # Find matching closing single quote
            j = i + 1
            while j < len(s):
                if s[j] == "\\" and j + 1 < len(s):
                    j += 2
                    continue
                if s[j] == "'":
                    break
                j += 1
            inner = s[i + 1:j].replace('"', '\\"')
            result.append(f'"{inner}"')
            i = j + 1
        elif s[i] == '"':
            # Skip double-quoted strings as-is
            j = i + 1
            while j < len(s):
                if s[j] == "\\" and j + 1 < len(s):
                    j += 2
                    continue
                if s[j] == '"':
                    break
                j += 1
            result.append(s[i:j + 1])
            i = j + 1
        else:
            result.append(s[i])
            i += 1
    return "".join(result)


def _encode_schema_code(code_str: str) -> str:
    """Encode code for schema storage (frank format: newline→/////n, backtick→/////tilde)."""
    return code_str.replace("\n", "/////n").replace("`", "/////tilde")


def _build_schema_item(section: str, key: str, value: str | dict) -> dict:
    """Build a schema metadata entry for a code-backed item (mirrors frank's buildSchemaItemFromData)."""
    code_str = value if isinstance(value, str) else json.dumps(value, indent=2, default=str)
    item: dict = {
        "title": key,
        "key": key,
        "type": section,
        "code": _encode_schema_code(f"export default {code_str}"),
    }
    if section in ("components", "pages"):
        item.update({"settings": {"gridOptions": {}}, "props": {}, "interactivity": [], "dataTypes": [], "error": None})
    return item


def _build_changes_and_schema(data: dict) -> tuple[list, list, list]:
    """Build coarse changes, granular changes, and orders from project data.

    Mirrors the CLI push pipeline: frank → computeCoarseChanges → preprocessChanges.

    Returns (changes, granular_changes, orders).
    """
    changes = []
    granular = []
    orders = []

    for section_key, section_data in data.items():
        if section_key not in _DATA_KEYS:
            continue
        if not isinstance(section_data, dict):
            # Scalar or list values (e.g., state, dependencies)
            changes.append(["update", [section_key], section_data])
            granular.append(["update", [section_key], section_data])
            continue

        section_item_keys = []

        for item_key, item_value in section_data.items():
            path = [section_key, item_key]
            changes.append(["update", path, item_value])
            section_item_keys.append(item_key)

            # Build granular changes for nested objects
            if isinstance(item_value, dict):
                item_keys = []
                for prop_key, prop_value in item_value.items():
                    granular.append(["update", path + [prop_key], prop_value])
                    item_keys.append(prop_key)
                if item_keys:
                    orders.append({"path": path, "keys": item_keys})
            else:
                granular.append(["update", path, item_value])

            # Auto-generate schema for code sections
            if section_key in _CODE_SECTIONS:
                schema_item = _build_schema_item(section_key, item_key, item_value)
                schema_path = ["schema", section_key, item_key]
                changes.append(["update", schema_path, schema_item])
                # Delete old schema.code to force regeneration
                granular.append(["delete", schema_path + ["code"]])
                for sk, sv in schema_item.items():
                    granular.append(["update", schema_path + [sk], sv])

        if section_item_keys:
            orders.append({"path": [section_key], "keys": section_item_keys})

    return changes, granular, orders




def to_platform_json(source_code: str, section: str = "components") -> dict | None:
    """Platform JSON for the exports of `source_code`, keyed by section.

    None when the source has no `export const` / `export default`. A default
    export of designSystem, state, dependencies or config is the whole section;
    any other default export is the section's `default` item.
    """
    parsed = _parse_js_to_json(source_code)
    if not parsed:
        return None
    result: dict = {}
    for name, raw_value in parsed.items():
        converted = _js_obj_to_json(raw_value) if isinstance(raw_value, str) else raw_value
        if name == "__default__":
            if section in ("designSystem", "state", "dependencies", "config"):
                result[section] = converted
            else:
                result.setdefault(section, {})["default"] = converted
        else:
            result.setdefault(section, {})[name] = converted
    return result
