# Shared catalog publishing: administrator setup

The application and `config/config.json` remain in this repository. Editors save
session drafts and explicitly publish them to GitHub. Each publication commits
the JSON catalog and `config/als_data_cleaning_tool_dicts.R` together in one branch
update. Both files remain at the previous revision if the update is rejected.
The R script records its source catalog's Git blob SHA. New sessions load the
published catalog; existing sessions retain their current revision until they
choose **Load latest shared catalog**. Editing is blocked while a batch contains
sample groups. Historical/uploaded catalogs cannot be published directly.

## 1. Register an organization-owned GitHub App

Open the [AWQP organization's settings](https://github.com/organizations/CSU-Agricultural-Water-Quality-Program/settings/apps).
Choose **Developer settings > GitHub Apps > New GitHub App**. An organization
owner or authorized App manager must do this.

- Name: a unique name such as `CSU AWQP Label Editor`.
- Homepage URL: `https://awqp-label-maker.streamlit.app`.
- Leave callback and setup URLs blank.
- Leave user authorization during installation and Device Flow unchecked.
- Under Webhook, uncheck **Active**. No webhook URL or webhook secret is needed.
- Repository permissions: **Contents: Read and write**. Metadata read access is automatic.
- Leave other permissions and event subscriptions unset.
- For where the App can be installed, choose **Only on this account**.
- Create the App and record its **Client ID** from its settings page. This is not
  the client secret. No OAuth client secret is needed for this integration.

See [GitHub's registration instructions](https://docs.github.com/en/apps/creating-github-apps/registering-a-github-app/registering-a-github-app).

## 2. Generate its private key and install it

On the App's settings page, open **Credentials > Key pairs > New key**.
If your interface shows the older layout, use **Private keys > Generate a private key**.
GitHub downloads a `.pem` file. Store it securely outside the repository.

Choose **Install App**, select the AWQP organization, and choose **Only select
repositories > awqp-label-maker**. Install it. You do not need to copy an
installation ID: the application looks it up using the repository.

See [private key management](https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/managing-private-keys-for-github-apps)
and [installing your own App](https://docs.github.com/en/apps/using-github-apps/installing-your-own-github-app).

## 3. Make the integration code available to Streamlit

Deploy this change to the branch/file the hosted app actually uses. The prepared
defaults are `main` and `app.py`; confirm them in the app's deployment settings.
The new requirements include Requests and PyJWT with cryptographic support.
Until `github_catalog.enabled` is true, the existing local-file/manual-export
workflow remains available. This preparation does not itself deploy or publish.

If repository rules require pull requests or prohibit App commits, direct
publishing will be rejected. Review the applicable rules with an organization
maintainer. Do not disable protections for the entire organization. A future
pull-request publishing workflow would need additional implementation.

## 4. Enter credentials directly in Streamlit Secrets

Open [Streamlit Community Cloud](https://share.streamlit.io/), find the existing
AWQP app, and open **Settings > Secrets**. Preserve existing secrets, including
the editor password. Merge this template into them:

```toml
admin_password = "KEEP_YOUR_EXISTING_EDITOR_PASSWORD"

[github_catalog]
enabled = true
owner = "CSU-Agricultural-Water-Quality-Program"
repository = "awqp-label-maker"
branch = "main"
client_id = "PASTE_THE_GITHUB_APP_CLIENT_ID"
private_key = '''-----BEGIN RSA PRIVATE KEY-----
PASTE_THE_ENTIRE_PEM_FILE_HERE
-----END RSA PRIVATE KEY-----'''
```

The triple single quotes preserve the private key's actual line breaks. Replace
the entire PEM placeholder with the downloaded file's contents, including its
actual BEGIN/END lines. Do not put a real key in `secrets.example.toml`, GitHub,
or the chat. Root-level TOML settings such as `admin_password` belong before the
`[github_catalog]` header. Keep any other existing sections intact.

Save the settings and reload the app. The app automatically obtains short-lived
installation tokens. No user needs to generate or paste tokens when editing.

See [Streamlit secrets management](https://docs.streamlit.io/deploy/streamlit-community-cloud/deploy-your-app/secrets-management).

## 5. Test together before relying on shared publishing

Tell Codex that setup is complete and confirm the target branch and live URL.
You may share the public App settings URL or Client ID if troubleshooting needs
it; do not share the private key, editor password, or installation tokens.

Use a controlled edit and restore it afterward:

1. Open the app in two independent browser sessions and note each catalog revision.
2. Unlock Label Editor in session A, save a small draft, and confirm it is not yet
   visible in session B. Review the saved changes and provide a change summary.
3. Click **Publish changes** and confirm that one GitHub commit contains the JSON
   change and its generated R dictionaries. Metadata in the R file must identify
   that commit's `config/config.json` blob SHA.
4. Open a fresh session and confirm it loads the change. In session B, explicitly
   load the latest shared catalog and confirm the same result.
5. Confirm a batch is not silently changed by another user's publication, and
   that switching catalogs requires explicit discard consent for a pending batch.
6. Test two editors starting from the same revision: the second publication must
   report a conflict and retain its draft rather than overwrite the first.
7. Restart the hosted app and confirm the published catalog persists. Restore the
   temporary edit through the same editor/publish workflow.

If the shared catalog cannot be loaded, shared mode displays an error rather
than silently using an older bundled catalog. Failed publication retains the
draft. If a request times out, inspect GitHub history before retrying: the commit
may have succeeded even if its response did not reach the app.

## Handoff

Give at least two AWQP maintainers access to manage the GitHub App and Streamlit
deployment. Document private-key replacement and catalog restoration. GitHub
commits identify the integration; a shared editor password does not identify the
individual person who edited. Change summaries provide context, not verified
personal attribution. SharePoint copies remain manual. The shared R dictionary
file is automatic; fetching it and retaining an offline fallback in the ALS tool
requires a separate ALS-side change.

The existing App's **Contents: Read and write** permission also covers the Git
tree, commit, and reference operations used for joint publication. No new App
credential fields or permissions are needed. Repository protections still apply.
For manual pushes that change the JSON or generator, the included **Update ALS R
dictionaries** Actions workflow regenerates an outdated export in a follow-up
commit. GitHub Actions must be enabled and allowed to push under repository rules.

## Local verification

With the project requirements installed, run:

```powershell
python -m unittest discover -s tests -v
```

The tests use synthetic keys and mocked GitHub responses. They cannot confirm
actual organization permissions, deployment propagation, or restart behavior.
