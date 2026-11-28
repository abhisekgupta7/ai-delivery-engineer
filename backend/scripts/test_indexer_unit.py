
from app.modules.repositories.indexer import index_source_file


def get_declaration(index: dict, name: str) -> dict:
    matches = [
        declaration
        for declaration in index["declarations"]
        if declaration["name"] == name
    ]

    assert len(matches) == 1, (
        f"Expected exactly one declaration named {name!r}, "
        f"found {len(matches)}"
    )

    return matches[0]


def test_module_declarations_and_exports():
    source = """
import { something } from "./something";

export const publicValue = 10;

export function publicFunction() {
    const localValue = 20;

    function nestedFunction() {
        const nestedLocal = 30;
    }

    return localValue;
}

const privateValue = 40;
"""

    index = index_source_file(
        path="src/example.ts",
        file_sha="test-sha",
        source_text=source,
    )

    assert get_declaration(index, "publicValue")["exported"] is True
    assert get_declaration(index, "publicFunction")["exported"] is True
    assert get_declaration(index, "privateValue")["exported"] is False

    names = {
        declaration["name"]
        for declaration in index["declarations"]
    }

    assert "localValue" not in names
    assert "nestedFunction" not in names
    assert "nestedLocal" not in names

    print("PASS: module scope and export handling")


def test_destructured_bindings():
    source = """
export const { POST, GET } = handlers;

const {
    originalName: localName,
    shorthand,
    nested: { nestedValue },
} = source;

const [first, second] = values;
"""

    index = index_source_file(
        path="src/destructuring.ts",
        file_sha="test-sha",
        source_text=source,
    )

    names = {
        declaration["name"]
        for declaration in index["declarations"]
    }

    expected = {
        "POST",
        "GET",
        "localName",
        "shorthand",
        "nestedValue",
        "first",
        "second",
    }

    assert expected.issubset(names)

    assert "originalName" not in names
    assert "nested" not in names

    assert get_declaration(index, "POST")["exported"] is True
    assert get_declaration(index, "GET")["exported"] is True
    assert get_declaration(index, "localName")["exported"] is False

    print("PASS: destructured bindings")


def test_default_exports():
    source = """
export default function namedFunction() {
    return true;
}

export const namedValue = 10;
"""

    index = index_source_file(
        path="src/defaults.ts",
        file_sha="test-sha",
        source_text=source,
    )

    default_exports = [
        item
        for item in index["exports"]
        if item["exported_name"] == "default"
    ]

    assert len(default_exports) == 1
    assert default_exports[0]["name"] == "namedFunction"

    print("PASS: named default exports")


def test_anonymous_default_expression():
    source = """
export default defineConfig({
    strict: true,
});
"""

    index = index_source_file(
        path="src/config.ts",
        file_sha="test-sha",
        source_text=source,
    )

    default_exports = [
        item
        for item in index["exports"]
        if item["exported_name"] == "default"
    ]

    assert len(default_exports) == 1
    assert default_exports[0]["name"] is None
    assert default_exports[0]["kind"] == "default_expression"

    assert len(index["declarations"]) == 0

    print("PASS: anonymous default expression")


def test_class_members():
    source = """
export class ExampleService {
    public name = "example";

    constructor() {}

    public execute() {
        const localValue = 10;
        return localValue;
    }
}
"""

    index = index_source_file(
        path="src/example.ts",
        file_sha="test-sha",
        source_text=source,
    )

    class_declaration = get_declaration(index, "ExampleService")

    assert class_declaration["kind"] == "class"
    assert class_declaration["exported"] is True

    members = [
        item
        for item in index["declarations"]
        if item.get("parent_class") == "ExampleService"
    ]

    member_names = {item["name"] for item in members}

    assert "execute" in member_names
    assert "name" in member_names

    assert all(item["scope"] == "class" for item in members)

    all_names = {
        item["name"]
        for item in index["declarations"]
    }

    assert "localValue" not in all_names

    print("PASS: class members and nested local scope")


def test_tsx_with_ampersands():
    source = """
export default function Home() {
    return (
        <div>
            Latest technologies & practices
            TypeScript & Tailwind CSS
        </div>
    );
}
"""

    index = index_source_file(
        path="src/page.tsx",
        file_sha="test-sha",
        source_text=source,
    )

    assert get_declaration(index, "Home")["exported"] is True

    # The parser may report the ampersands as syntax errors.
    # Recoverable declarations should still be indexed.
    assert index["has_syntax_errors"] is True

    print("PASS: TSX partial parsing and declaration recovery")


def main():
    tests = [
        test_module_declarations_and_exports,
        test_destructured_bindings,
        test_default_exports,
        test_anonymous_default_expression,
        test_class_members,
        test_tsx_with_ampersands,
    ]

    print("=" * 60)
    print("AI DELIVERY ENGINEER - INDEXER UNIT TESTS")
    print("=" * 60)

    for test in tests:
        test()

    print("\nALL INDEXER UNIT TESTS PASSED")


if __name__ == "__main__":
    main()
