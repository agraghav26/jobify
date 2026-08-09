# Jobify Chromium extension distribution

Status: local unpacked build verified; Chrome Web Store release not yet published

Last reviewed: 2026-08-09

## Goal

Provide the normal Chrome **Add to Chrome** installation and automatic-update
experience without weakening Jobify's local, single-user security boundary. Store
distribution changes how Chrome installs and updates the extension; it does not host
the Jobify dashboard, database, profile, documents, or pairing credentials.

For this deployment, the recommended first channel is a **Private Chrome Web Store
item** restricted to the operator's trusted Google account. Private items still go
through Chrome Web Store review and install from a normal store URL. An **Unlisted**
item is a later option only if link-based installation by anyone who has the URL is
deliberately desired.

## Supported installation choices

| Choice | Intended use | Who can install | Jobify decision |
|---|---|---|---|
| Load unpacked from `extension/dist` | Development and controlled local canaries | Someone with the trusted source directory and Developer mode | Supported for development only |
| Private Chrome Web Store item | Personal or trusted-tester release | Only configured trusted Google accounts or groups | Recommended first release |
| Unlisted Chrome Web Store item | Link-only distribution | Anyone who obtains the Web Store URL | Not enabled without a deliberate privacy decision |
| Public Chrome Web Store item | Searchable general distribution | Any supported Chrome user | Out of current local single-user scope |
| Self-hosted CRX | Managed enterprise deployment | Administrators using enterprise policy; limited Linux alternatives | Not a personal macOS/Windows installation path |

Chrome's supported distribution model matters here: on macOS and Windows, normal
direct installation must come from the Chrome Web Store unless an administrator
uses enterprise policy. Publishing a ZIP or CRX on GitHub does not create a safe
**Add to Chrome** flow. See Chrome's official
[distribution guidance](https://developer.chrome.com/docs/extensions/how-to/distribute)
and [alternative installation rules](https://developer.chrome.com/docs/extensions/how-to/distribute/install-extensions).

## Current release readiness

Already complete:

- Manifest V3 package with one narrow purpose: reviewed Greenhouse/Lever form fill.
- No Submit capability, remotely hosted code, analytics, persistent ATS host access,
  page-world listener, or arbitrary database/filesystem API.
- Temporary `activeTab` access plus optional exact-loopback permission requested
  during explicit pairing.
- Deterministic build and allowlisted ZIP contents through `make extension-package`.
- Unit, security, API, Uvicorn, local-fixture, and production-MV3 disposable-profile
  canaries with unexpected network aborted.
- Explicit localhost pairing, revocation, preview, approval, stale-form fencing,
  sensitive-answer reconfirmation, Undo, and manual-only final submission.

The current `0.5.6` ZIP is suitable for controlled local installation but must **not**
be uploaded to the Chrome Web Store yet. Complete these store-readiness gaps first:

1. Add reviewed extension icons to the manifest/package, including the required
   128x128 store icon and appropriate toolbar sizes. Update the package allowlist and
   security tests so only the approved image files are admitted.
2. Create the required store media: at least one accurate 1280x800 or 640x400
   screenshot and the required 440x280 promotional image. Use only sanitized local
   fixtures; never expose a real profile, résumé, employer form, or pairing code.
3. Publish a stable privacy-policy URL. Chrome requires disclosure even when profile
   and form data are processed only on the user's device. The policy must describe
   the single purpose, local data handling, optional loopback transfer, retention,
   revocation, no advertising/sale, and no human access to user data.
4. Prepare exact reviewer test instructions. Explain that Jobify requires a local
   dashboard, pairing, and a supported form. Provide a temporary schema-v6 database,
   sanitized Greenhouse/Lever fixtures, and a deterministic localhost launch path;
   never provide the active database or require a live ATS submission.
5. Add store-listing copy and permission justifications for `activeTab`, `scripting`,
   `storage`, `sidePanel`, and optional `http://127.0.0.1/*`. State clearly that the
   extension inventories only the user-selected active form and never submits it.
6. Replace release-version strings duplicated across the manifest, package tool, CI,
   and artifact name with one validated release-version workflow. Every Web Store
   upload must have a version greater than the previous upload.

Chrome's official preparation requirements cover manifest metadata and a ZIP whose
`manifest.json` is at its root. The privacy form requires a single-purpose statement,
permission explanations, data-use disclosures, and a privacy-policy URL:

- [Prepare the extension](https://developer.chrome.com/docs/webstore/prepare)
- [Supply listing images](https://developer.chrome.com/docs/webstore/images)
- [Fill out privacy fields](https://developer.chrome.com/docs/webstore/cws-dashboard-privacy)
- [Chrome Web Store user-data policy](https://developer.chrome.com/docs/webstore/user_data)

### Required privacy-policy substance

The eventual public privacy policy must match the implementation exactly:

- The user-invoked extension observes the canonical supported application URL and
  visible form structure: labels, control metadata, blank/nonblank state, structural
  controls, select labels/hashes, and short-lived current values used in page memory
  for salted fingerprints and Undo. It does not send raw pre-existing field values,
  page HTML, cookies, employer credentials, hidden inputs, Submit controls, CAPTCHA
  answers, or arbitrary browser history to Jobify.
- The extension sends sanitized inventory, target identity, selected action IDs,
  sensitive-action confirmations, fill/validation/Undo counts, and an explicit
  application confirmation only to the paired loopback dashboard. The dashboard
  returns approved mapped values and capability-scoped selected document bytes.
- `chrome.storage.local` retains only a random installation UUID plus the exact
  loopback origin, pairing ID, and bearer credential. It does not use Chrome Sync and
  does not retain profile values, form inventories, employer answers, or document
  bytes. **Forget pairing** deletes the pairing record and localhost permission while
  retaining the installation UUID.
- Jobify's local SQLite database and managed-document directory retain the approved
  profile, sensitive facts, immutable documents, selections, hashed pairing/audit
  metadata, and application-confirmation history. Revocation and browser uninstall
  do not delete that local history or private-data backups; there is no automatic
  Phase 5.5 retention cleanup.
- The extension sends nothing to a Jobify publisher cloud service and uses no
  analytics, advertising, sale, profiling, or unrelated data use. Do not claim that
  local files, SQLite sensitive facts, or the extension bearer are application-level
  encrypted; their protection comes from local device/browser access controls.
- Pairing traffic is exact-origin HTTP on `127.0.0.1`, not TLS. Its security fences
  are same-device loopback, strict Host/Origin checks, optional host permission,
  installation/protocol binding, bearer authentication, capabilities, no cookies,
  no redirects, and revocation. Confirm the Chrome Web Store's current same-device
  secure-transmission treatment before submission.
- During an approved fill, the chosen employer page receives the selected saved
  values and document bytes. Employer-authored scripts may observe or autosave those
  values before the user personally clicks Submit; the listing and policy must say
  this plainly.

Do not select **no user data** merely because processing is local. Review the current
Store form conservatively for personally identifiable information, website/form
content, the user-invoked URL, user-provided documents/answers, location fields,
optional health/sensitive declarations, compensation facts, the extension's own
authentication credential, and cover-letter/employer-answer text. Recheck Google's
current checkbox definitions at submission time rather than copying an old form.

## One-time publisher setup

These are deliberate external account actions and are never performed by Jobify or
its tests:

1. Choose a durable publisher Google account. Chrome recommends an address monitored
   for policy, rejection, takedown, and update notices; transferring ownership later
   is a separate process.
2. Register in the Chrome Web Store Developer Dashboard, accept the agreement, pay
   the one-time registration fee, and verify the contact email.
3. Add the intended installer account under trusted testers. Do not write that email
   address, account credentials, payment details, or verification material into this
   repository.
4. Create one Chrome Web Store item and choose **Private / trusted testers** in its
   Distribution settings. All visibility modes receive the same policy review.

Official references:

- [Register a developer account](https://developer.chrome.com/docs/webstore/register)
- [Set up the developer account and trusted testers](https://developer.chrome.com/docs/webstore/set-up-account)
- [Choose Private, Unlisted, or Public visibility](https://developer.chrome.com/docs/webstore/cws-dashboard-distribution)

## First private release

Do not use the active database, normal browser profile, live ATS pages, or Telegram as
release fixtures.

1. Complete every store-readiness gap above and review the final diff.
2. Increment the manifest/package version and update the release notes.
3. Run the isolated release gates:

   ```bash
   make check
   make test
   make docs-check
   make extension-check
   make extension-package
   shasum -a 256 extension/artifacts/jobify-reviewed-autofill-<VERSION>.zip
   ```

4. Build and hash the package twice. Require byte-identical ZIPs, the expected
   manifest version, no symlinks, no source maps, and exactly the reviewed allowlist.
5. Inspect the archive before upload. It must contain no database, `.env`, log,
   résumé/document, test fixture with personal data, credential, token, pairing code,
   private key, or remotely executable code.
6. In the Developer Dashboard choose **Add new item** and upload the deterministic
   ZIP. The Chrome Web Store signs the published item and assigns its stable item ID.
7. Complete Store Listing, Privacy, Distribution, and Test instructions. Keep
   visibility **Private**, select only the trusted tester set, and choose deferred
   publishing so approval does not release automatically.
8. Submit for review. New items and permission-sensitive changes may take longer;
   wait for the actual dashboard result rather than assuming a date.
9. After approval, confirm the package version, permissions, listing, privacy text,
   tester restriction, and release hash record before explicitly publishing.

See Chrome's official [publishing workflow](https://developer.chrome.com/docs/webstore/publish/)
and [review process](https://developer.chrome.com/docs/webstore/review-process).

## Normal installation and local pairing

After the Private item is published:

1. Sign the intended Chrome profile into an allowlisted trusted-tester Google account.
2. Revoke the old unpacked installation's pairing, then disable/remove that unpacked
   copy. The first Store build has a different extension origin and must receive a
   new pairing; keeping both copies creates ambiguous toolbar entries.
3. Open the private Chrome Web Store item URL and choose **Add to Chrome**, then
   approve Chrome's displayed permissions. Chrome installs the Store-signed build;
   Developer mode and **Load unpacked** are no longer required.
4. Start the local Jobify dashboard with only the bridge enabled and Telegram still
   disabled:

   ```dotenv
   AUTOFILL_BRIDGE_ENABLED=true
   AUTOFILL_DASHBOARD_ORIGIN=http://127.0.0.1:8000
   TELEGRAM_NOTIFICATIONS_ENABLED=false
   ```

5. In **Your application details → Browser autofill**, create a five-minute pairing
   code. Open Jobify from the extension toolbar and enter the code. Verify that the
   dashboard lists exactly the intended browser installation.
6. Stop the rollout before any live employer form. A later live use remains a
   separate user-observed action with mandatory preview, explicit fill approval,
   employer-form review, and the user's own Submit click.

The Store distributes extension code only. It does not make `127.0.0.1` remotely
reachable and it never receives the local SQLite database, application profile, or
managed documents.

Installation identity, extension-local storage, optional localhost permission, and
pairing are Chrome-profile-specific. Chrome profile sync is not an authorization
mechanism and must not be relied on to copy or approve Jobify credentials.

## Updates and rollback

For every update:

1. Keep the same Chrome Web Store item so the extension ID and pairing origin remain
   stable.
2. Increase the version, rerun all release gates, create a deterministic full ZIP,
   update any changed listing/privacy metadata, and submit the update for review.
3. Use deferred publishing. Existing users keep the current published version until
   the approved update is explicitly released; Chrome then updates it normally.
4. Treat any new permission as a product/security decision because Chrome may require
   the user to approve it again or disable the extension.
5. Preserve backward-compatible extension storage and protocol handling so the
   Chrome Web Store's previous-version rollback remains safe. Test rollback locally.
6. If a released version is defective, use the Developer Dashboard's Web Store
   rollback to republish the previous package under a new version, then verify the
   installed version and local pairing health.

Official references:

- [Update a Chrome Web Store item](https://developer.chrome.com/docs/webstore/update/)
- [Rollback a published item](https://developer.chrome.com/docs/webstore/rollback)

## Recovery and revocation

- Revoke a pairing from Jobify before removing or replacing the browser profile.
- **Forget pairing** removes the extension credential and optional localhost
  permission from that installation.
- Unpublishing prevents new store installs but is not a database rollback and must
  not be used as one.
- If the store package is rejected, keep using only the verified unpacked development
  build while addressing the cited policy issue. Never broaden permissions, add
  remote code, or weaken origin/authentication checks merely to pass review.
- Database/profile recovery continues to use Jobify's verified private-data backup;
  extension installation and Web Store rollback never restore private data.
