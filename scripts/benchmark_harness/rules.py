import json
import plistlib
import re
import unicodedata
from pathlib import Path

from .core import require

LEGACY_ROLE_GROUPS_V1 = {
    "button": ["AXButton"],
    "text_input": ["AXTextField", "AXTextArea", "AXComboBox"],
    "text": ["AXStaticText"],
    "list": ["AXList", "AXTable", "AXOutline"],
    "item": ["AXRow", "AXCell"],
    "window": ["AXWindow"],
}
ROLE_GROUPS = {
    "button": ["AXButton", "AXMenuButton", "AXPopUpButton"],
    "text_input": ["AXTextField", "AXTextArea", "AXComboBox", "AXSearchField"],
    "toggle": ["AXCheckBox", "AXSwitch", "AXToggle"],
    "choice": ["AXRadioButton", "AXTab"],
    "choice_group": ["AXTabGroup", "AXRadioGroup", "AXSegmentedControl"],
    "list": ["AXList", "AXTable", "AXOutline"],
    "item": ["AXRow", "AXCell"],
    "text": ["AXStaticText"],
    "window": ["AXWindow"],
    "dialog": ["AXSheet", "AXDialog", "AXPopover", "AXDrawer"],
    "menu_item": ["AXMenuItem"],
    "slider": ["AXSlider"],
    "link": ["AXLink"],
    "disclosure": ["AXDisclosureTriangle"],
}
SUPPORTED_ROLE_EQUIVALENCES = (ROLE_GROUPS, LEGACY_ROLE_GROUPS_V1)
DIALOG_WINDOW_SUBROLES = frozenset({"AXDialog", "AXSystemDialog", "AXSheet"})
APP_NAME_TOKEN = "{APP_NAME}"
DYNAMIC_TOKEN = "{DYNAMIC}"
CHROME_SUBROLES = frozenset({
    "AXCloseButton",
    "AXMinimizeButton",
    "AXZoomButton",
    "AXFullScreenButton",
    "AXToolbarButton",
})
SKIPPED_LAYOUT_ROLES = frozenset({
    "AXScrollBar",
    "AXValueIndicator",
    "AXSplitter",
    "AXGrowArea",
    "AXScrollArea",
    "AXSplitGroup",
    "AXLayoutArea",
    "AXLayoutItem",
    "AXUnknown",
})
AX_FIELDS = {
    "role": "AXRole",
    "subrole": "AXSubrole",
    "children": "AXChildren",
    "identifier": "AXIdentifier",
    "title": "AXTitle",
    "description": "AXDescription",
    "help": "AXHelp",
    "value": "AXValue",
    "enabled": "AXEnabled",
    "selected": "AXSelected",
    "focused": "AXFocused",
    "expanded": "AXExpanded",
    "disclosing": "AXDisclosing",
    "mark": "AXMenuItemMarkChar",
    "shortcut": "AXMenuItemCmdChar",
}
MENU_ROLES = {"AXMenuBar", "AXMenuBarItem", "AXMenu", "AXMenuItem"}
MENU_ROOT_ROLES = {"AXMenuBar", "AXExtrasMenuBar"}
INTERACTIVE_ROLES = frozenset({
    "AXButton",
    "AXMenuButton",
    "AXPopUpButton",
    "AXCheckBox",
    "AXRadioButton",
    "AXRadioGroup",
    "AXComboBox",
    "AXTextField",
    "AXTextArea",
    "AXSearchField",
    "AXSlider",
    "AXTab",
    "AXTabGroup",
    "AXSegmentedControl",
    "AXIncrementor",
    "AXDisclosureTriangle",
    "AXLink",
    "AXMenuItem",
    "AXMenuBarItem",
    "AXToggle",
    "AXSwitch",
    "AXColorWell",
    "AXDateField",
})
INTERACTIVE_ACTIONS = frozenset({
    "AXPress",
    "AXConfirm",
    "AXShowMenu",
    "AXIncrement",
    "AXDecrement",
    "AXPick",
})


def expand_work_templates(value, work):
    if isinstance(value, str):
        path = str(work)
        home = str(Path.home())
        if path == home:
            display = "~"
        elif path.startswith(home + "/"):
            display = "~/" + path[len(home) + 1:]
        else:
            display = path
        return value.replace("{work}", path).replace("{work_display}", display)
    if isinstance(value, list):
        return [expand_work_templates(item, work) for item in value]
    if isinstance(value, dict):
        return {key: expand_work_templates(item, work) for key, item in value.items()}
    return value


def normalized(value):
    return unicodedata.normalize("NFKC", value).strip() if isinstance(value, str) else value


def normalize_text(value):
    if value is None or isinstance(value, bool):
        return None
    text = unicodedata.normalize("NFKC", str(value)).strip()
    return text or None


def normalize_label(value):
    if not isinstance(value, str):
        return None
    text = re.sub(r"\s+", " ", unicodedata.normalize("NFKC", value)).strip()
    if not text:
        return None
    if text.endswith("...") and text[:-3].strip():
        text = text[:-3].strip()
    return text.casefold()


def replace_app_name(text, app_name):
    if not isinstance(text, str):
        return text
    cleaned = normalize_text(app_name)
    if not cleaned:
        return text
    escaped = re.escape(cleaned)
    if cleaned.isascii() and any(ch.isalnum() for ch in cleaned):
        pattern = re.compile(rf"(?<![A-Za-z0-9]){escaped}(?![A-Za-z0-9])")
        return pattern.sub(APP_NAME_TOKEN, text)
    return text.replace(cleaned, APP_NAME_TOKEN)


def role_group_for(role, subrole=None, groups=ROLE_GROUPS):
    if not isinstance(role, str) or not role:
        return ""
    eff_groups = groups if isinstance(groups, dict) and groups else ROLE_GROUPS
    if role == "AXWindow" and subrole in DIALOG_WINDOW_SUBROLES and "dialog" in eff_groups:
        return "dialog"
    for group_name, roles in eff_groups.items():
        if role in roles:
            return group_name
    return role


def effective_role_group(node, groups=ROLE_GROUPS):
    if not isinstance(node, dict):
        return ""
    return role_group_for(node.get("role"), subrole=node.get("subrole"), groups=groups)


def count_list_items(node):
    if not isinstance(node, dict):
        return 0
    children = [child for child in (node.get("children") or []) if isinstance(child, dict)]
    rows = [child for child in children if child.get("role") == "AXRow"]
    if rows:
        return len(rows)
    cells = [child for child in children if child.get("role") == "AXCell"]
    if cells:
        return len(cells)
    if node.get("role") in {"AXTable", "AXOutline"}:
        return 0
    excluded_roles = SKIPPED_LAYOUT_ROLES | {"AXColumn", "AXHeader"}
    return sum(
        1 for child in children
        if child.get("role") not in excluded_roles
        and child.get("subrole") not in CHROME_SUBROLES
    )


def _selector_uses_app_name(selector):
    if not isinstance(selector, dict):
        return False
    if isinstance(selector.get("name"), str) and APP_NAME_TOKEN in selector["name"]:
        return True
    if isinstance(selector.get("attributes"), dict):
        for val in selector["attributes"].values():
            if isinstance(val, str) and APP_NAME_TOKEN in val:
                return True
    if isinstance(selector.get("ancestor"), dict):
        return _selector_uses_app_name(selector["ancestor"])
    return False


def infer_snapshot_app_names(snapshot, brand_tokens=None):
    tokens = []
    for item in brand_tokens or ():
        cleaned = normalize_text(item)
        if cleaned:
            tokens.append(cleaned)
    if isinstance(snapshot, dict):
        for key in ("app_name", "display_name", "bundle_name", "bundle_id"):
            cleaned = normalize_text(snapshot.get(key))
            if cleaned:
                tokens.append(cleaned)
        raw_path = snapshot.get("app_path")
        if isinstance(raw_path, str) and raw_path.strip():
            app_path = Path(raw_path).expanduser()
            if app_path.suffix == ".app" and app_path.stem:
                tokens.append(app_path.stem)
            plist_path = app_path / "Contents/Info.plist"
            if app_path.is_dir() and plist_path.is_file():
                try:
                    with plist_path.open("rb") as handle:
                        info = plistlib.load(handle)
                except (OSError, ValueError, plistlib.InvalidFileException):
                    info = None
                if isinstance(info, dict):
                    for plist_key in ("CFBundleDisplayName", "CFBundleName"):
                        cleaned = normalize_text(info.get(plist_key))
                        if cleaned:
                            tokens.append(cleaned)
    deduped = list(dict.fromkeys(tokens))
    deduped.sort(key=lambda item: (-len(item), item))
    return tuple(deduped)


def _apply_app_name_tokens(value, app_names):
    if not isinstance(value, str) or not app_names:
        return value
    out = value
    for token in app_names:
        out = replace_app_name(out, token)
    return out


def same(left, right):
    return json.dumps(left, ensure_ascii=False, sort_keys=True) == json.dumps(right, ensure_ascii=False, sort_keys=True)


def _spec_roles(spec, groups):
    constraints = []
    if "role" in spec:
        constraints.append({spec["role"]})
    if "roles" in spec:
        constraints.append(set(spec["roles"]))
    if "role_group" in spec:
        rg = spec["role_group"]
        group_roles = set(groups.get(rg, []))
        if rg == "dialog" and "dialog" in groups:
            group_roles.add("AXWindow")
        constraints.append(group_roles)
    if not constraints:
        return None
    allowed = constraints[0]
    for item in constraints[1:]:
        allowed = allowed & item
    return allowed


def _ignore_menu_bar_structure_errors(selector, groups):
    roles = _spec_roles(selector, groups)
    if roles is not None and roles.isdisjoint(MENU_ROLES):
        return True
    if "ancestor" in selector:
        ancestor_roles = _spec_roles(selector["ancestor"], groups)
        surface_roles = {"AXWindow"} | set(groups.get("dialog", ()))
        if ancestor_roles is not None and ancestor_roles <= surface_roles:
            return True
    return False


def matches_node(node, spec, groups=ROLE_GROUPS, *, app_names=()):
    eff_groups = groups if isinstance(groups, dict) and groups else ROLE_GROUPS
    tests = []
    gaps = []
    unreadable = node.get("unreadable", {})
    has_role_spec = "role" in spec or "roles" in spec or "role_group" in spec
    if has_role_spec:
        role = node.get("role")
        if (
            "AXRole" in unreadable
            or "AXRole" in node.get("attribute_errors", {})
            or not isinstance(role, str)
            or not role
        ):
            tests.append(None)
            gaps.append("AXRole")
        else:
            if "role" in spec:
                tests.append(role == spec["role"])
            if "roles" in spec:
                tests.append(role in spec["roles"])
            if "role_group" in spec:
                target_group = spec["role_group"]
                if role == "AXWindow" and node.get("subrole") in DIALOG_WINDOW_SUBROLES and "dialog" in eff_groups:
                    tests.append(target_group == "dialog")
                else:
                    tests.append(role in eff_groups.get(target_group, ()))
    for field, expected in {**spec.get("attributes", {}),
                            **({"identifier": spec["identifier"]} if "identifier" in spec else {})}.items():
        ax_field = AX_FIELDS.get(field, field)
        if ax_field in unreadable:
            tests.append(None)
            gaps.append(ax_field)
        else:
            actual_val = node.get(field)
            if app_names and isinstance(expected, str) and APP_NAME_TOKEN in expected:
                actual_val = _apply_app_name_tokens(actual_val, app_names)
            tests.append(same(normalized(actual_val), normalized(expected)))
    if "name" in spec:
        expected_label = normalize_label(spec["name"])
        fields = ("title", "description", "value") if node.get("role") == "AXStaticText" else ("title", "description")
        known_match = False
        if expected_label is not None:
            for field in fields:
                ax_field = AX_FIELDS.get(field, field)
                if ax_field in unreadable:
                    continue
                raw_val = node.get(field)
                if not isinstance(raw_val, str):
                    continue
                candidate_val = _apply_app_name_tokens(raw_val, app_names) if app_names else raw_val
                if normalize_label(candidate_val) == expected_label:
                    known_match = True
                    break
        unknown = [AX_FIELDS.get(field, field) for field in fields if AX_FIELDS.get(field, field) in unreadable]
        tests.append(True if known_match else None if unknown else False)
        if not known_match:
            gaps.extend(unknown)
    if False in tests:
        return False, []
    return (None, gaps) if None in tests else (True, [])


def select(snapshot, selector, groups=ROLE_GROUPS, *, require_fields=(), allow_uncertain_when_matched=False, brand_tokens=None):
    require(isinstance(snapshot, dict) and isinstance(snapshot.get("roots"), list), "AX 证据缺少 roots")
    eff_groups = groups if isinstance(groups, dict) and groups else ROLE_GROUPS
    app_names = infer_snapshot_app_names(snapshot, brand_tokens) if _selector_uses_app_name(selector) else ()
    ignore_menu_bar = _ignore_menu_bar_structure_errors(selector, eff_groups)
    menu_selector = (_spec_roles(selector, eff_groups) or set()).intersection(MENU_ROLES)
    entries = []
    structural_errors = []

    def walk(nodes, ancestors, *, in_menu_bar=False):
        for node in nodes:
            require(isinstance(node, dict), "AX 节点无效")
            unreadable = node.get("unreadable", {})
            require(isinstance(unreadable, dict), "AX unreadable 格式无效")
            attribute_errors = node.get("attribute_errors", {})
            require(isinstance(attribute_errors, dict), "AX attribute_errors 格式无效")
            children = node.get("children", [])
            require(isinstance(children, list), f"AX 结构不完整，无法可靠定位：{node.get('path')}")
            role = node.get("role")
            role_valid = (
                isinstance(role, str)
                and bool(role)
                and "AXRole" not in unreadable
                and "AXRole" not in attribute_errors
            )
            node_in_menu_bar = in_menu_bar or (not ancestors and role_valid and role in MENU_ROOT_ROLES)
            child_error = unreadable.get("AXChildren", attribute_errors.get("AXChildren"))
            help_search = (menu_selector and node_in_menu_bar and role == "AXTextField"
                           and node.get("subrole") == "AXSearchField"
                           and node.get("identifier") == "_SC_SEARCH_FIELD" and child_error == -25200)
            structural_broken = not role_valid or (child_error is not None and not help_search) or node.get("truncated")
            if structural_broken:
                if node_in_menu_bar and ignore_menu_bar:
                    if role_valid:
                        walk(children, ancestors + [node], in_menu_bar=node_in_menu_bar)
                    continue
                structural_errors.append(f"AX 结构不完整，无法可靠定位：{node.get('path')}")
                if role_valid:
                    entries.append((node, ancestors))
                walk(children, ancestors + [node], in_menu_bar=node_in_menu_bar)
                continue
            entries.append((node, ancestors))
            walk(children, ancestors + [node], in_menu_bar=node_in_menu_bar)

    walk(snapshot["roots"], [])

    values = []
    uncertain = []
    for node, ancestors in entries:
        match, gaps = matches_node(node, selector, eff_groups, app_names=app_names)
        if match is False:
            continue
        if "ancestor" in selector:
            outcomes = [matches_node(parent, selector["ancestor"], eff_groups, app_names=app_names) for parent in ancestors]
            if any(result is True for result, _ in outcomes):
                ancestor_match = True
            elif any(result is None for result, _ in outcomes):
                ancestor_match = None
                gaps.extend(field for result, fields in outcomes if result is None for field in fields)
            else:
                ancestor_match = False
            if ancestor_match is False:
                continue
            if ancestor_match is None:
                match = None
        if match is None:
            uncertain.append({"path": node.get("path"), "fields": sorted(set(gaps))})
        else:
            values.append(node)
    if "index" in selector:
        values = values[selector["index"]:selector["index"] + 1]
    if not (allow_uncertain_when_matched and values):
        require(not structural_errors, structural_errors[0] if structural_errors else "")
        require(not uncertain, "AX 属性不完整，无法可靠定位：" + json.dumps(uncertain, ensure_ascii=False))
    for node in values:
        missing = [
            field for field in require_fields
            if AX_FIELDS.get(field, field) in node.get("unreadable", {})
            or AX_FIELDS.get(field, field) in node.get("attribute_errors", {})
        ]
        require(not missing, f"AX 断言字段不可读：{node.get('path')}：{missing}")
    return values


def _without_ax_layout(value):
    if isinstance(value, dict):
        return {key: _without_ax_layout(item) for key, item in value.items() if key not in {"path", "frame"}}
    if isinstance(value, list):
        return [_without_ax_layout(item) for item in value]
    return value
