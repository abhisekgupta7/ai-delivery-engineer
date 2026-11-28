
import ast
import posixpath
from pathlib import PurePosixPath
from typing import Any

from tree_sitter_language_pack import get_parser

from app.integrations.github.client import GitHubClient


SUPPORTED_LANGUAGES = {
    ".ts": "typescript",
    ".tsx": "tsx",
    ".js": "javascript",
    ".mjs": "javascript",
    ".py": "python",
}

UNSUPPORTED_SOURCE_EXTENSIONS = {
    ".c", ".cc", ".cpp", ".cs", ".go", ".h", ".hpp",
    ".java", ".kt", ".kts", ".php", ".rb", ".rs", ".scala", ".swift",
}

DECLARATION_NODE_TYPES = {
    "function_declaration": "function",
    "generator_function_declaration": "function",
    "class_declaration": "class",
    "interface_declaration": "interface",
    "type_alias_declaration": "type",
    "enum_declaration": "enum",
}

VARIABLE_DECLARATION_NODE_TYPES = {
    "lexical_declaration",
    "variable_declaration",
}

CLASS_METHOD_NODE_TYPES = {
    "method_definition",
}

CLASS_PROPERTY_NODE_TYPES = {
    "public_field_definition",
    "property_definition",
    "field_definition",
}


def get_language(path: str) -> str | None:
    return SUPPORTED_LANGUAGES.get(
        PurePosixPath(path).suffix.lower()
    )


def get_node_text(node: Any, source: bytes) -> str:
    return source[node.start_byte:node.end_byte].decode(
        "utf-8",
        errors="replace",
    )


def walk_nodes(node: Any):
    yield node

    for child in node.children:
        yield from walk_nodes(child)


def get_node_name(node: Any, source: bytes) -> str | None:
    name_node = node.child_by_field_name("name")

    if name_node is None:
        return None

    return get_node_text(name_node, source)


def extract_binding_names(
    pattern_node: Any,
    source: bytes,
) -> list[str]:
    """
    Extract local binding names from identifiers and destructuring patterns.
    """

    if pattern_node is None:
        return []

    node_type = pattern_node.type

    if node_type in {
        "identifier",
        "shorthand_property_identifier_pattern",
    }:
        return [get_node_text(pattern_node, source)]

    if node_type == "pair_pattern":
        value_node = pattern_node.child_by_field_name("value")

        if value_node is not None:
            return extract_binding_names(value_node, source)

        named_children = pattern_node.named_children

        if named_children:
            return extract_binding_names(
                named_children[-1],
                source,
            )

        return []

    if node_type == "assignment_pattern":
        left_node = pattern_node.child_by_field_name("left")

        if left_node is not None:
            return extract_binding_names(left_node, source)

        named_children = pattern_node.named_children

        if named_children:
            return extract_binding_names(
                named_children[0],
                source,
            )

        return []

    if node_type == "rest_pattern":
        names = []

        for child in pattern_node.named_children:
            names.extend(
                extract_binding_names(child, source)
            )

        return names

    if node_type in {
        "object_pattern",
        "array_pattern",
    }:
        names = []

        for child in pattern_node.named_children:
            names.extend(
                extract_binding_names(child, source)
            )

        return names

    return []


def get_variable_kind(node: Any) -> str:
    value_node = node.child_by_field_name("value")

    if value_node is not None and value_node.type in {
        "arrow_function",
        "function_expression",
        "generator_function",
    }:
        return "function"

    return "variable"


def extract_variable_declarations(
    declaration_node: Any,
    source: bytes,
    exported: bool,
) -> list[dict[str, Any]]:
    declarations = []

    for child in declaration_node.children:
        if child.type != "variable_declarator":
            continue

        name_node = child.child_by_field_name("name")

        if name_node is None:
            continue

        names = extract_binding_names(name_node, source)

        for name in names:
            declarations.append({
                "name": name,
                "kind": get_variable_kind(child),
                "line": child.start_point.row + 1,
                "end_line": child.end_point.row + 1,
                "exported": exported,
                "scope": "module",
            })

    return declarations


def extract_class_members(
    class_node: Any,
    source: bytes,
    class_name: str,
) -> list[dict[str, Any]]:
    members = []

    body = class_node.child_by_field_name("body")

    if body is None:
        return members

    for child in body.children:
        if child.type not in (
            CLASS_METHOD_NODE_TYPES | CLASS_PROPERTY_NODE_TYPES
        ):
            continue

        name = get_node_name(child, source)

        if name is None:
            continue

        kind = (
            "method"
            if child.type in CLASS_METHOD_NODE_TYPES
            else "property"
        )

        members.append({
            "name": name,
            "kind": kind,
            "line": child.start_point.row + 1,
            "end_line": child.end_point.row + 1,
            "exported": False,
            "scope": "class",
            "parent_class": class_name,
        })

    return members


def extract_declaration_node(
    node: Any,
    source: bytes,
    exported: bool,
) -> list[dict[str, Any]]:
    if node.type in VARIABLE_DECLARATION_NODE_TYPES:
        return extract_variable_declarations(
            declaration_node=node,
            source=source,
            exported=exported,
        )

    declaration_kind = DECLARATION_NODE_TYPES.get(node.type)

    if declaration_kind is None:
        return []

    name = get_node_name(node, source)

    if name is None:
        return []

    declaration = {
        "name": name,
        "kind": declaration_kind,
        "line": node.start_point.row + 1,
        "end_line": node.end_point.row + 1,
        "exported": exported,
        "scope": "module",
    }

    declarations = [declaration]

    if declaration_kind == "class":
        declarations.extend(
            extract_class_members(
                class_node=node,
                source=source,
                class_name=name,
            )
        )

    return declarations


def extract_declarations(
    root: Any,
    source: bytes,
) -> list[dict[str, Any]]:
    """
    Extract module-level declarations and direct class members.

    Nested function declarations and local variables are deliberately
    excluded from the module-level index.
    """

    declarations = []

    for node in root.children:
        if node.type == "export_statement":
            declaration_node = node.child_by_field_name(
                "declaration"
            )

            if declaration_node is None:
                continue

            declarations.extend(
                extract_declaration_node(
                    node=declaration_node,
                    source=source,
                    exported=True,
                )
            )

            continue

        declarations.extend(
            extract_declaration_node(
                node=node,
                source=source,
                exported=False,
            )
        )

    return declarations


def extract_imports(
    root: Any,
    source: bytes,
) -> list[dict[str, Any]]:
    """
    Extract ES module imports and their imported symbols.

    Supports:
    - Named imports
    - Aliased imports
    - Default imports
    - Namespace imports
    - Side-effect imports
    - Combined default and named imports
    """

    imports = []

    for node in walk_nodes(root):
        if node.type != "import_statement":
            continue

        source_node = node.child_by_field_name("source")

        if source_node is None:
            continue

        # Tree-sitter exposes import_clause as a direct child,
        # not as a named field.
        clause = next(
            (
                child
                for child in node.children
                if child.type == "import_clause"
            ),
            None,
        )

        imported_symbols = []

        if clause is not None:
            for child in clause.children:

                # Default import:
                # import React from "react"
                if child.type == "identifier":
                    imported_symbols.append({
                        "imported": "default",
                        "local": get_node_text(child, source),
                        "kind": "default",
                    })

                # Namespace import:
                # import * as React from "react"
                elif child.type == "namespace_import":
                    identifiers = [
                        item
                        for item in child.children
                        if item.type == "identifier"
                    ]

                    if identifiers:
                        imported_symbols.append({
                            "imported": "*",
                            "local": get_node_text(
                                identifiers[-1],
                                source,
                            ),
                            "kind": "namespace",
                        })

                # Named imports:
                # import { createUser } from "@/lib/users"
                elif child.type == "named_imports":
                    for specifier in child.children:
                        if specifier.type != "import_specifier":
                            continue

                        name_node = specifier.child_by_field_name(
                            "name"
                        )
                        alias_node = specifier.child_by_field_name(
                            "alias"
                        )

                        if name_node is None:
                            continue

                        imported_name = get_node_text(
                            name_node,
                            source,
                        )

                        local_name = (
                            get_node_text(alias_node, source)
                            if alias_node is not None
                            else imported_name
                        )

                        imported_symbols.append({
                            "imported": imported_name,
                            "local": local_name,
                            "kind": "named",
                        })

        kinds = {
            symbol["kind"]
            for symbol in imported_symbols
        }

        if not kinds:
            import_kind = "side_effect"
        elif len(kinds) > 1:
            import_kind = "mixed"
        else:
            import_kind = next(iter(kinds))

        imports.append({
            "source": get_node_text(
                source_node,
                source,
            ).strip("\"'"),
            "import_clause": (
                get_node_text(clause, source)
                if clause is not None
                else None
            ),
            "import_kind": import_kind,
            "imported_symbols": imported_symbols,
            "line": node.start_point.row + 1,
        })

    return imports


def extract_exports(
    root: Any,
    source: bytes,
) -> list[dict[str, Any]]:
    """
    Extract declaration exports, named exports, re-exports and defaults.
    """

    exports = []

    for node in root.children:
        if node.type != "export_statement":
            continue

        source_node = node.child_by_field_name("source")
        declaration_node = node.child_by_field_name("declaration")

        source_value = (
            get_node_text(source_node, source).strip("\"'")
            if source_node is not None
            else None
        )

        if declaration_node is not None:
            declarations = extract_declaration_node(
                node=declaration_node,
                source=source,
                exported=True,
            )

            statement_text = get_node_text(node, source).lstrip()
            is_default = statement_text.startswith(
                "export default"
            )

            if declarations:
                for declaration in declarations:
                    name = declaration["name"]

                    exports.append({
                        "name": name,
                        "alias": None,
                        "exported_name": (
                            "default" if is_default else name
                        ),
                        "source": None,
                        "kind": "declaration",
                        "line": declaration["line"],
                    })

            elif is_default:
                exports.append({
                    "name": None,
                    "alias": None,
                    "exported_name": "default",
                    "source": None,
                    "kind": "default_expression",
                    "line": node.start_point.row + 1,
                })

            continue

        found_specifier = False

        for child in walk_nodes(node):
            if child.type != "export_specifier":
                continue

            name_node = child.child_by_field_name("name")
            alias_node = child.child_by_field_name("alias")

            if name_node is None:
                continue

            name = get_node_text(name_node, source)
            alias = (
                get_node_text(alias_node, source)
                if alias_node is not None
                else None
            )

            exports.append({
                "name": name,
                "alias": alias,
                "exported_name": alias or name,
                "source": source_value,
                "kind": "specifier",
                "line": child.start_point.row + 1,
            })

            found_specifier = True

        if found_specifier:
            continue

        statement_text = get_node_text(node, source).lstrip()

        if statement_text.startswith("export default"):
            exports.append({
                "name": None,
                "alias": None,
                "exported_name": "default",
                "source": None,
                "kind": "default_expression",
                "line": node.start_point.row + 1,
            })

        elif source_value is not None and "*" in statement_text:
            exports.append({
                "name": "*",
                "alias": None,
                "exported_name": "*",
                "source": source_value,
                "kind": "star",
                "line": node.start_point.row + 1,
            })

    return exports


def extract_syntax_diagnostics(
    root: Any,
    source: bytes,
) -> list[dict[str, Any]]:
    diagnostics = []

    for node in walk_nodes(root):
        if not node.is_error and not node.is_missing:
            continue

        diagnostics.append({
            "node_type": node.type,
            "is_error": node.is_error,
            "is_missing": node.is_missing,
            "line": node.start_point.row + 1,
            "column": node.start_point.column + 1,
            "end_line": node.end_point.row + 1,
            "end_column": node.end_point.column + 1,
            "snippet": get_node_text(node, source)[:200],
        })

    return diagnostics


def index_source_file(
    path: str,
    file_sha: str,
    source_text: str,
) -> dict[str, Any]:
    language = get_language(path)

    if language is None:
        raise ValueError(f"Unsupported source file: {path}")

    if language == "python":
        return index_python_source_file(path, file_sha, source_text)

    parser = get_parser(language)
    source = source_text.encode("utf-8")

    tree = parser.parse(source)
    root = tree.root_node

    imports = extract_imports(root, source)
    exports = extract_exports(root, source)
    declarations = extract_declarations(root, source)
    diagnostics = extract_syntax_diagnostics(root, source)

    has_syntax_errors = root.has_error

    return {
        "path": path,
        "sha": file_sha,
        "language": language,
        "line_count": source_text.count("\n") + (
            1 if source_text else 0
        ),
        "has_syntax_errors": has_syntax_errors,
        "parse_status": (
            "partial" if has_syntax_errors else "clean"
        ),
        "syntax_error_count": len(diagnostics),
        "syntax_diagnostics": diagnostics,
        "imports": imports,
        "exports": exports,
        "declarations": declarations,
    }


def index_python_source_file(
    path: str,
    file_sha: str,
    source_text: str,
) -> dict[str, Any]:
    try:
        tree = ast.parse(source_text, filename=path)
        syntax_diagnostics: list[dict[str, Any]] = []
    except SyntaxError as exc:
        tree = ast.Module(body=[], type_ignores=[])
        syntax_diagnostics = [{
            "node_type": "SyntaxError",
            "is_error": True,
            "is_missing": False,
            "line": exc.lineno or 1,
            "column": exc.offset or 1,
            "end_line": exc.end_lineno or exc.lineno or 1,
            "end_column": exc.end_offset or exc.offset or 1,
            "snippet": (exc.text or "").strip()[:200],
            "message": exc.msg,
        }]

    imports: list[dict[str, Any]] = []
    declarations: list[dict[str, Any]] = []
    exports: list[dict[str, Any]] = []

    for node in tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                imports.append({
                    "source": alias.name,
                    "import_clause": alias.asname,
                    "import_kind": "python_import",
                    "imported_symbols": [{
                        "imported": alias.name,
                        "local": alias.asname or alias.name.split(".")[0],
                        "kind": "module",
                    }],
                    "line": node.lineno,
                    "relative_level": 0,
                })
        elif isinstance(node, ast.ImportFrom):
            imports.append({
                "source": node.module or "",
                "import_clause": None,
                "import_kind": "python_from",
                "imported_symbols": [
                    {
                        "imported": alias.name,
                        "local": alias.asname or alias.name,
                        "kind": "name",
                    }
                    for alias in node.names
                ],
                "line": node.lineno,
                "relative_level": node.level,
            })
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            kind = "class" if isinstance(node, ast.ClassDef) else "function"
            declaration = {
                "name": node.name,
                "kind": kind,
                "line": node.lineno,
                "end_line": getattr(node, "end_lineno", node.lineno),
                "exported": not node.name.startswith("_"),
                "scope": "module",
            }
            declarations.append(declaration)
            if declaration["exported"]:
                exports.append({
                    "name": node.name,
                    "alias": None,
                    "exported_name": node.name,
                    "source": None,
                    "kind": "declaration",
                    "line": node.lineno,
                })
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if not isinstance(target, ast.Name):
                    continue
                declaration = {
                    "name": target.id,
                    "kind": "variable",
                    "line": node.lineno,
                    "end_line": getattr(node, "end_lineno", node.lineno),
                    "exported": not target.id.startswith("_"),
                    "scope": "module",
                }
                declarations.append(declaration)
                if declaration["exported"]:
                    exports.append({
                        "name": target.id,
                        "alias": None,
                        "exported_name": target.id,
                        "source": None,
                        "kind": "declaration",
                        "line": node.lineno,
                    })

    return {
        "path": path,
        "sha": file_sha,
        "language": "python",
        "line_count": source_text.count("\n") + (1 if source_text else 0),
        "has_syntax_errors": bool(syntax_diagnostics),
        "parse_status": "partial" if syntax_diagnostics else "clean",
        "syntax_error_count": len(syntax_diagnostics),
        "syntax_diagnostics": syntax_diagnostics,
        "imports": imports,
        "exports": exports,
        "declarations": declarations,
    }


def build_index_document(
    snapshot: dict[str, Any],
    indexed_files: list[dict[str, Any]],
) -> dict[str, Any]:
    declaration_counts: dict[str, int] = {}
    total_imports = 0
    total_exports = 0
    total_declarations = 0
    files_with_syntax_errors = 0
    total_syntax_errors = 0

    for file in indexed_files:
        total_imports += len(file["imports"])
        total_exports += len(file["exports"])
        total_declarations += len(file["declarations"])
        total_syntax_errors += file["syntax_error_count"]

        if file["has_syntax_errors"]:
            files_with_syntax_errors += 1

        for declaration in file["declarations"]:
            kind = declaration["kind"]
            declaration_counts[kind] = declaration_counts.get(kind, 0) + 1

    unsupported_source_paths = sorted(
        file["path"]
        for file in snapshot["files"]
        if posixpath.splitext(file["path"])[1].lower()
        in UNSUPPORTED_SOURCE_EXTENSIONS
    )

    return {
        "schema_version": "1.3",
        "repository": snapshot["repository"],
        "commit": {"sha": snapshot["commit"]["sha"]},
        "summary": {
            "total_source_files": len(indexed_files),
            "unsupported_source_files": len(unsupported_source_paths),
            "unsupported_source_paths": unsupported_source_paths,
            "total_imports": total_imports,
            "total_exports": total_exports,
            "total_declarations": total_declarations,
            "files_with_syntax_errors": files_with_syntax_errors,
            "total_syntax_errors": total_syntax_errors,
            "declarations_by_kind": declaration_counts,
        },
        "files": sorted(indexed_files, key=lambda item: item["path"]),
    }


async def build_repository_index(
    github: GitHubClient,
    snapshot: dict[str, Any],
) -> dict[str, Any]:
    """
    Build a structural source-code index from an exact repository commit.
    """

    repository = snapshot["repository"]
    commit_sha = snapshot["commit"]["sha"]

    owner = repository["owner"]
    repo = repository["name"]

    indexed_files = []

    source_files = [
        file
        for file in snapshot["files"]
        if get_language(file["path"]) is not None
        and not file.get("is_symlink", False)
    ]

    for position, file in enumerate(source_files, start=1):
        path = file["path"]

        source_text = await github.get_file_content(
            owner=owner,
            repo=repo,
            path=path,
            ref=commit_sha,
        )

        indexed_files.append(
            index_source_file(
                path=path,
                file_sha=file["sha"],
                source_text=source_text,
            )
        )

    return build_index_document(snapshot, indexed_files)
