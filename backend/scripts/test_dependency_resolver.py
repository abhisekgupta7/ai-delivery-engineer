
from app.modules.repositories.dependency_resolver import (
    load_tsconfig_paths,
    resolve_import_path,
)


KNOWN_FILES = {
    "src/lib/db/index.ts",
    "src/lib/db/schema.ts",
    "src/components/Navbar.tsx",
    "src/components/ui/button.tsx",
    "src/actions/summary.ts",
    "src/utils/index.ts",
}


PATHS = {
    "@/*": ["./src/*"],
}


def resolve(importer: str, source: str):
    return resolve_import_path(
        importer_path=importer,
        import_source=source,
        known_files=KNOWN_FILES,
        paths=PATHS,
    )


def test_relative_import():
    result = resolve(
        "src/actions/summary.ts",
        "../lib/db/schema",
    )

    assert result["status"] == "resolved"
    assert result["resolved_path"] == "src/lib/db/schema.ts"
    assert result["resolution_kind"] == "relative"


def test_alias_import():
    result = resolve(
        "src/actions/summary.ts",
        "@/lib/db/schema",
    )

    assert result["status"] == "resolved"
    assert result["resolved_path"] == "src/lib/db/schema.ts"
    assert result["resolution_kind"] == "alias"


def test_directory_index_resolution():
    result = resolve(
        "src/actions/summary.ts",
        "@/lib/db",
    )

    assert result["status"] == "resolved"
    assert result["resolved_path"] == "src/lib/db/index.ts"


def test_tsx_resolution():
    result = resolve(
        "src/app/page.tsx",
        "@/components/Navbar",
    )

    assert result["status"] == "resolved"
    assert result["resolved_path"] == "src/components/Navbar.tsx"


def test_explicit_js_to_ts_substitution():
    result = resolve(
        "src/actions/summary.ts",
        "../lib/db/schema.js",
    )

    assert result["status"] == "resolved"
    assert result["resolved_path"] == "src/lib/db/schema.ts"


def test_external_package():
    result = resolve(
        "src/actions/summary.ts",
        "drizzle-orm",
    )

    assert result["status"] == "external"
    assert result["resolved_path"] is None


def test_unresolved_internal_import():
    result = resolve(
        "src/actions/summary.ts",
        "../lib/nonexistent",
    )

    assert result["status"] == "unresolved"
    assert result["resolution_kind"] == "relative"


def test_load_tsconfig_paths():
    config = {
        "compilerOptions": {
            "paths": {
                "@/*": ["./src/*"],
            }
        }
    }

    paths, base_url = load_tsconfig_paths(config)

    assert paths == {"@/*": ["./src/*"]}
    assert base_url is None


def main():
    tests = [
        test_relative_import,
        test_alias_import,
        test_directory_index_resolution,
        test_tsx_resolution,
        test_explicit_js_to_ts_substitution,
        test_external_package,
        test_unresolved_internal_import,
        test_load_tsconfig_paths,
    ]

    print("=" * 60)
    print("AI DELIVERY ENGINEER - DEPENDENCY RESOLVER TESTS")
    print("=" * 60)

    for test in tests:
        test()
        print(f"PASS: {test.__name__}")

    print("\nALL DEPENDENCY RESOLVER TESTS PASSED")


if __name__ == "__main__":
    main()
