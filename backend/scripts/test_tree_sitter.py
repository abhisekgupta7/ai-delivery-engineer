
from tree_sitter_language_pack import get_parser


SAMPLES = {
    "typescript": b"export const answer: number = 42;",
    "tsx": b"export function Page() { return <main>Hello</main>; }",
    "javascript": b"export const answer = 42;",
}


def main():
    print("=" * 55)
    print("TREE-SITTER LANGUAGE VERIFICATION")
    print("=" * 55)

    for language, source in SAMPLES.items():
        parser = get_parser(language)
        tree = parser.parse(source)

        if tree is None:
            raise RuntimeError(f"Parsing failed: {language}")

        root = tree.root_node

        print(f"\nLanguage : {language}")
        print(f"Root     : {root.type}")
        print(f"Has error: {root.has_error}")

        if root.has_error:
            raise RuntimeError(f"Syntax errors detected: {language}")

    print("\nSUCCESS: All three parsers are working.")


if __name__ == "__main__":
    main()
