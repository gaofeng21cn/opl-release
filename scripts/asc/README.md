# App Store Connect

Maintain the common REST transport, pagination, availability rules, build attachment and screenshot uploader in `asc-client.mjs`. The product scripts select territories, version defaults and review metadata. The checked-in copies let each product run from a clean checkout with Node.js alone.

From the release tooling repository, with both product checkout paths set, refresh the copies and run the offline tests.

```sh
node --test scripts/asc/asc-client.test.mjs
cp scripts/asc/asc-client.mjs "${LINK_ROOT:?}/scripts/asc-client.mjs"
cp scripts/asc/asc-client.mjs "${NETFLEET_ROOT:?}/scripts/apple/asc-client.mjs"
node --test "$LINK_ROOT/scripts/asc-appstore.test.mjs" "$LINK_ROOT/scripts/asc-testflight.test.mjs"
node --check "$NETFLEET_ROOT/scripts/apple/asc-appstore.mjs"
```

Only reads retry automatically. The uploader checks delivery state after an ambiguous response. Inspect a timed-out reservation or chunk in App Store Connect before running the command again. A replacement run can remove existing screenshots.
