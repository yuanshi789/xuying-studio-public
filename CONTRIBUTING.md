# Contributing

Thanks for helping improve Xuying Studio.

## Before opening a change

1. Create an issue for large behavior or architecture changes.
2. Keep the change focused and explain the user-visible behavior.
3. Never commit secrets, local databases, uploaded media, generated workbooks, private deployment files, or unredacted logs.
4. Add or update tests for behavior changes.
5. Run the relevant checks:

```bash
git diff --check
cd ai-fusion-video && ./mvnw -B -ntp test
cd ../ai-fusion-video-web && pnpm lint && pnpm exec tsc --noEmit
```

## Pull requests

Describe the problem, the approach, how it was tested, and any provider-specific or deployment-specific limitations. Screenshots are welcome for UI changes, but remove personal data and credentials first.
