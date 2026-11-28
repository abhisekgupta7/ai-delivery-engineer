
import asyncio

from app.integrations.gemini.client import GeminiClient


async def main():
    client = GeminiClient()

    try:
        result = await client.generate_review(
            """
            Review this code for a real, actionable defect.

            File: app.py
            Added line 2: password = "hardcoded-secret"

            Return a concise review. If reporting this issue, use:
            file_path: app.py
            line_start: 2
            line_end: 2
            evidence: password = "hardcoded-secret"

            Do not invent additional files or lines.
            """
        )

        print("GEMINI RESPONSE RECEIVED")
        print("Summary:", result.summary)
        print("Findings:", len(result.findings))

        for finding in result.findings:
            print(
                finding.severity.value,
                finding.file_path,
                finding.line_start,
                finding.title,
            )

    finally:
        await client.close()


if __name__ == "__main__":
    asyncio.run(main())
