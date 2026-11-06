"""Path defaults every agent shares: what counts as a test, what is never reviewed, what is a contract."""

DEFAULT_TEST_GLOBS = [
    "**/test_*.py", "**/*_test.py", "**/tests/**", "**/__tests__/**",
    "**/*.test.ts", "**/*.test.js", "**/*.spec.ts", "**/*_test.go", "**/*Test.java", "**/*Test.kt",
]
DEFAULT_IGNORE = [
    ".github/**", "**/node_modules/**", "**/vendor/**", "**/dist/**", "**/build/**", "**/generated/**",
    "**/*.min.js", "**/*.lock", "**/package-lock.json", "**/yarn.lock", "**/pnpm-lock.yaml",
    "**/go.sum", "**/poetry.lock", "**/uv.lock",
]
DEFAULT_CONTRACTS = [
    "**/openapi*.y*ml", "**/openapi/**/*.y*ml", "**/swagger*.y*ml", "**/*.proto",
    "**/schema.graphql", "**/migrations/**",
]


def ignores(extra: list[str] | None = None) -> list[str]:
    return DEFAULT_IGNORE + list(extra or [])
