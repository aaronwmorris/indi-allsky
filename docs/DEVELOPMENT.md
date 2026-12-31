# Development

## Browser tests

The Flask chart-editor regression tests use Playwright with Chromium. Playwright is
a pinned development dependency in `package.json` and `package-lock.json`, so a
normal `npm ci` installs the test runner without a separate package install.

From the repository root, install the JavaScript dependencies and Chromium:

```sh
npm ci
npx playwright install chromium
```

On Linux, install the required system libraries as well:

```sh
npx playwright install --with-deps chromium
```

The browser tests run as part of the normal test suite:

```sh
npm test
```

Playwright is used only for development and testing; it is not a runtime
dependency of indi-allsky.
