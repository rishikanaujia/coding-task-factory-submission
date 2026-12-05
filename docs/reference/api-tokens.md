# Using Task Factory from a script

**Status:** describes what is built (slice P6f).

Anything a member can do in the browser with repositories, runs and tasks can be done from a script with an API token. The routes are the ones the browser uses; the running product describes them at `/api/v1/docs`.

## Make a token

In the product, open your account (your initials in the top bar), then **API tokens**, then **Create token**. Choose the workspace, whether the token may only read or may also change things, and how long it lives. Its value is shown once: copy it then.

A token:

- works in one workspace and nowhere else;
- does no more than you can at the moment it is used, and never what only an owner can (settings, members, model keys, credentials);
- cannot reach anything about your account;
- stops working when it expires, when you or an owner revoke it, when you change your password, or when you leave the workspace.

## Use it

Send it in the `Authorization` header. A token in an address is ignored.

```bash
export TASK_FACTORY=https://your-task-factory.example
export WORKSPACE=<workspace id>          # in the address of any API request the browser makes
export TOKEN=<the value you copied>      # keep it out of your shell history and your repository

# Read the accepted tasks.
curl -s -H "Authorization: Bearer $TOKEN" \
  "$TASK_FACTORY/api/v1/workspaces/$WORKSPACE/tasks"

# Start a run with the workspace's defaults. Needs a token that may change things.
curl -s -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"repository_id": "<repository id>"}' \
  "$TASK_FACTORY/api/v1/workspaces/$WORKSPACE/runs"

# Watch it.
curl -s -H "Authorization: Bearer $TOKEN" \
  "$TASK_FACTORY/api/v1/workspaces/$WORKSPACE/runs/<run id>"
```

A run started with a token is yours, and its page says which token started it.

## Answers to expect

| Answer | Means |
|---|---|
| `401 invalid_token` | The token cannot be used: unknown, expired, revoked, or the workspace has switched tokens off. The answer does not say which |
| `401 not_signed_in` | The route is not a workspace's. A token works only under `/api/v1/workspaces/<its workspace>/` |
| `403 forbidden` | The token may only read, or the route is an owner's. Downloading a package counts as more than reading unless the workspace's owner has switched on "Viewers may download" (Settings, Export formats) |
| `404 not_found` | The workspace is not the token's, or the thing asked for is not there |
| `429 too_many_attempts` | Too many wrong tokens from this address. Wait and try again |
