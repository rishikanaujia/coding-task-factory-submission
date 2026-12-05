"use client";

import { useState, type FormEvent } from "react";

import Link from "next/link";

import { SectionHeading } from "@/components/settings/settings-shell";
import {
  Button,
  Card,
  Checkbox,
  ErrorNotice,
  Field,
  NO_AUTOFILL,
  Pill,
  Select,
  Tag,
  formatWhen,
} from "@/components/ui";
import {
  ApiError,
  api,
  useApi,
  useWorkspace,
  type ModelList,
  type SavedModel,
  type SpendingLimit,
} from "@/lib/client-api";
import { formatCount, formatMoney, monthName } from "@/lib/money";

/** Which field an error from the API belongs beside, if any. */
export function fieldOf(code: string): "name" | "endpoint" | "key" | "price" | null {
  if (code === "name_taken") return "name";
  if (code === "invalid_endpoint") return "endpoint";
  if (code === "key_required") return "key";
  if (code === "invalid_price") return "price";
  return null;
}

/** "3 in, 15 out", from the API's decimal text, without trailing noughts. */
export function priceText(model: SavedModel, currency: string): string {
  if (model.price_input == null || model.price_output == null) return "Not priced";
  const plain = (value: string) => String(Number(value));
  return `${plain(model.price_input)} in, ${plain(model.price_output)} out (${currency} for a million tokens)`;
}

/** The two price fields as the API takes them: text, or none when empty. */
function pricesOf(form: FormData) {
  const text = (name: string) => String(form.get(name) ?? "").trim() || null;
  return { price_input: text("price_input"), price_output: text("price_output") };
}

function asApiError(reason: unknown): ApiError {
  return reason instanceof ApiError
    ? reason
    : new ApiError(0, "unavailable", "Something went wrong. Try again.");
}

/** How a model's last test ended, in words. */
export function testText(model: SavedModel): string {
  switch (model.test_status) {
    case "testing":
      return "Sending one small request…";
    case "ok":
      return `Answered${
        typeof model.test_seconds === "number" ? ` in ${model.test_seconds} s` : ""
      }, ${formatWhen(model.tested_at)}`;
    case "failed":
      return `Did not answer, ${formatWhen(model.tested_at)}`;
    default:
      return "Not tested since it was saved or last changed.";
  }
}

/**
 * The key is typed into a field the page never reads back: it is taken from
 * the form when it is submitted, sent, and the form is cleared. It is not
 * kept in the page's state, and the API never returns it.
 */
function KeyField({ id, replacing, error }: { id: string; replacing: boolean; error?: string | null }) {
  return (
    <Field
      id={id}
      name="key"
      label={replacing ? "New key (optional)" : "Key"}
      type="password"
      {...NO_AUTOFILL}
      required={!replacing}
      placeholder={replacing ? "Saved. Type a new one to replace it" : undefined}
      hint={
        replacing
          ? "The saved key cannot be shown. Left empty, it stays as it is. Changing the endpoint needs the key again."
          : "Stored encrypted, sent only to this endpoint, and never shown again."
      }
      error={error}
    />
  );
}

function ModelFields({
  prefix,
  model,
  error,
  currency,
}: {
  prefix: string;
  model?: SavedModel;
  error: ApiError | null;
  currency: string;
}) {
  const field = error ? fieldOf(error.code) : null;
  return (
    <>
      <Field
        id={`${prefix}name`}
        name="name"
        label="Name"
        required
        defaultValue={model?.name}
        placeholder="Main model"
        hint="What members see when they choose it for a run."
        error={field === "name" ? error?.message : null}
      />
      <Field
        id={`${prefix}endpoint`}
        name="endpoint"
        label="Endpoint"
        required
        type="url"
        defaultValue={model?.endpoint ?? undefined}
        placeholder="https://api.example.com/v1"
        hint="An https address of an OpenAI-compatible API, on the public internet."
        error={field === "endpoint" ? error?.message : null}
      />
      <Field
        id={`${prefix}model`}
        name="model"
        label="Model name"
        required
        defaultValue={model?.model}
        hint="The model's name at that endpoint."
      />
      <KeyField
        id={`${prefix}key`}
        replacing={Boolean(model)}
        error={field === "key" ? error?.message : null}
      />
      <fieldset className="m-0 flex flex-col gap-2 border-0 p-0">
        <legend className="mb-1.5 p-0 text-xs font-medium text-ink">
          Price, in {currency} for a million tokens (optional)
        </legend>
        <div className="grid gap-4 sm:grid-cols-2">
          <Field
            id={`${prefix}price_input`}
            name="price_input"
            label="Input"
            inputMode="decimal"
            defaultValue={
              model?.price_input == null ? undefined : String(Number(model.price_input))
            }
            error={field === "price" ? error?.message : null}
          />
          <Field
            id={`${prefix}price_output`}
            name="price_output"
            label="Output"
            inputMode="decimal"
            defaultValue={
              model?.price_output == null ? undefined : String(Number(model.price_output))
            }
          />
        </div>
        <p className="m-0 text-xs text-muted">
          As your provider states it. With a price, the cost of this
          model&apos;s work is recorded from then on; without one, only its
          tokens are. Both or neither.
        </p>
      </fieldset>
      {error && !field ? <ErrorNotice>{error.message}</ErrorNotice> : null}
    </>
  );
}

function AddModel({
  base,
  currency,
  onSaved,
  onCancel,
}: {
  base: string;
  currency: string;
  onSaved: () => void;
  onCancel?: () => void;
}) {
  const [error, setError] = useState<ApiError | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const element = event.currentTarget;
    const form = new FormData(element);
    setBusy(true);
    setError(null);
    try {
      await api<SavedModel>(base, {
        method: "POST",
        body: JSON.stringify({
          name: form.get("name"),
          endpoint: form.get("endpoint"),
          model: form.get("model"),
          key: form.get("key"),
          ...pricesOf(form),
        }),
      });
      element.reset();
      onSaved();
    } catch (reason) {
      setError(asApiError(reason));
    }
    setBusy(false);
  }

  return (
    <Card title="Add a model">
      <form onSubmit={submit} className="flex max-w-[560px] flex-col gap-4">
        <ModelFields prefix="new-" error={error} currency={currency} />
        <div className="flex gap-3">
          <Button type="submit" disabled={busy}>
            {busy ? "Saving…" : "Save model"}
          </Button>
          {onCancel ? (
            <Button kind="secondary" onClick={onCancel}>
              Cancel
            </Button>
          ) : null}
        </div>
      </form>
    </Card>
  );
}

function EditModel({
  base,
  model,
  currency,
  onDone,
}: {
  base: string;
  model: SavedModel;
  currency: string;
  onDone: (saved: boolean) => void;
}) {
  const [error, setError] = useState<ApiError | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const key = String(form.get("key") ?? "");
    setBusy(true);
    setError(null);
    try {
      await api<SavedModel>(`${base}/${model.id}`, {
        method: "PATCH",
        body: JSON.stringify({
          name: form.get("name"),
          endpoint: form.get("endpoint"),
          model: form.get("model"),
          // Sent only when a new one was typed.
          ...(key ? { key } : {}),
          // Always sent: emptying both fields takes the price away.
          ...pricesOf(form),
        }),
      });
      onDone(true);
    } catch (reason) {
      setError(asApiError(reason));
      setBusy(false);
    }
  }

  return (
    <form
      onSubmit={submit}
      aria-label={`Change ${model.name}`}
      className="flex max-w-[560px] flex-col gap-4 py-2"
    >
      <ModelFields
        prefix={`edit-${model.id}-`}
        model={model}
        error={error}
        currency={currency}
      />
      <div className="flex gap-3">
        <Button type="submit" disabled={busy}>
          {busy ? "Saving…" : "Save changes"}
        </Button>
        <Button kind="secondary" onClick={() => onDone(false)}>
          Cancel
        </Button>
      </div>
    </form>
  );
}

function ModelRow({
  base,
  model,
  currency,
  onChanged,
}: {
  base: string;
  model: SavedModel;
  currency: string;
  onChanged: () => void;
}) {
  const [mode, setMode] = useState<"view" | "edit" | "confirm">("view");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function run(action: () => Promise<void>) {
    setBusy(true);
    setError(null);
    try {
      await action();
    } catch (reason) {
      setError(asApiError(reason).message);
      setMode("view");
    }
    setBusy(false);
  }

  const test = () =>
    run(async () => {
      await api<SavedModel>(`${base}/${model.id}/test`, { method: "POST" });
      // Read again: the list is then refreshed until the test has ended.
      onChanged();
    });
  const remove = () =>
    run(async () => {
      await api<void>(`${base}/${model.id}`, { method: "DELETE" });
      onChanged();
    });

  const defaults = [
    model.default_for_author ? "writing" : null,
    model.default_for_designer ? "designing" : null,
  ].filter(Boolean);

  return (
    <section
      aria-label={model.name}
      className="flex flex-col gap-4 rounded-card border border-line bg-surface p-5"
    >
      <div className="flex flex-wrap items-center gap-2.5">
        <h2 className="m-0 text-base font-semibold text-ink">{model.name}</h2>
        {defaults.length > 0 ? <Tag>Default for {defaults.join(" and ")}</Tag> : null}
        <span aria-live="polite" className="ml-auto">
          <TestPill model={model} />
        </span>
      </div>
      <dl className="m-0 grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <div className="min-w-0">
          <dt className="text-xs font-medium text-ink">Model</dt>
          <dd className="m-0 font-mono text-xs break-all">{model.model}</dd>
        </div>
        <div className="min-w-0">
          <dt className="text-xs font-medium text-ink">Endpoint</dt>
          <dd className="m-0 break-all">{model.endpoint}</dd>
        </div>
        <div className="min-w-0">
          <dt className="text-xs font-medium text-ink">Key</dt>
          <dd className="m-0">Saved {formatWhen(model.key_changed_at)}</dd>
        </div>
        <div className="min-w-0">
          <dt className="text-xs font-medium text-ink">Price</dt>
          <dd className="m-0">{priceText(model, currency)}</dd>
        </div>
      </dl>
      <p className="m-0 text-xs text-muted">{testText(model)}</p>
      {model.test_status === "failed" && model.test_message ? (
        <p className="m-0 text-xs break-words text-danger">{model.test_message}</p>
      ) : null}
      {error ? <ErrorNotice>{error}</ErrorNotice> : null}
      {mode === "view" ? (
        <div className="flex flex-wrap items-center gap-3">
          <Button
            kind="secondary"
            disabled={busy || model.test_status === "testing"}
            aria-label={`Test connection of ${model.name}`}
            onClick={test}
          >
            Test connection
          </Button>
          <Button
            kind="secondary"
            aria-label={`Change ${model.name}`}
            onClick={() => setMode("edit")}
          >
            Change
          </Button>
          <Button
            kind="danger"
            aria-label={`Remove ${model.name}`}
            onClick={() => setMode("confirm")}
          >
            Remove
          </Button>
        </div>
      ) : null}
      {mode === "confirm" ? (
        <div className="flex flex-wrap items-center gap-3">
          <span className="font-medium text-ink">
            Remove {model.name}? Its key is deleted and cannot be recovered.
          </span>
          <Button kind="danger" disabled={busy} onClick={remove}>
            Yes, remove it
          </Button>
          <Button kind="secondary" onClick={() => setMode("view")}>
            Keep it
          </Button>
        </div>
      ) : null}
      {mode === "edit" ? (
        <EditModel
          base={base}
          model={model}
          currency={currency}
          onDone={(saved) => {
            setMode("view");
            if (saved) onChanged();
          }}
        />
      ) : null}
    </section>
  );
}

/** A model's state, as the template's pill: the last test, in a word. */
function TestPill({ model }: { model: SavedModel }) {
  switch (model.test_status) {
    case "ok":
      return <Pill tone="ok">Connected</Pill>;
    case "failed":
      return <Pill tone="bad">Failed</Pill>;
    case "testing":
      return <Pill tone="busy">Testing</Pill>;
    default:
      return <Pill tone="warn">Not tested</Pill>;
  }
}

function Defaults({
  base,
  data,
  onSaved,
}: {
  base: string;
  data: ModelList;
  onSaved: (list: ModelList) => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const author = data.models.find((m) => m.default_for_author)?.id ?? "";
  const designer = data.models.find((m) => m.default_for_designer)?.id ?? "";

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    setBusy(true);
    setError(null);
    try {
      onSaved(
        await api<ModelList>(`${base}/defaults`, {
          method: "PUT",
          body: JSON.stringify({
            author_model_id: form.get("default_author") || null,
            designer_model_id: form.get("default_designer") || null,
          }),
        }),
      );
    } catch (reason) {
      setError(asApiError(reason).message);
    }
    setBusy(false);
  }

  const none = (server: string | null | undefined) =>
    server ? `None: the server's model (${server})` : "None";
  const options = data.models.map((m) => (
    <option key={m.id} value={m.id}>
      {m.name}
    </option>
  ));

  return (
    <form
      onSubmit={submit}
      // Chosen again when the saved defaults change.
      key={`${author}:${designer}`}
      className="flex max-w-[560px] flex-col gap-4"
    >
      <Select
        id="default_author"
        label="Default model for writing tasks"
        defaultValue={author}
      >
        <option value="">{none(data.server_author_model)}</option>
        {options}
      </Select>
      <Select
        id="default_designer"
        label="Default model for designing tasks"
        defaultValue={designer}
      >
        <option value="">{none(data.server_designer_model)}</option>
        {options}
      </Select>
      {error ? <ErrorNotice>{error}</ErrorNotice> : null}
      <div>
        <Button type="submit" kind="secondary" disabled={busy}>
          {busy ? "Saving…" : "Save defaults"}
        </Button>
      </div>
    </form>
  );
}

/**
 * The workspace's monthly limit on model spend, and whether reaching it
 * refuses new work.
 */
function Spending({ base, data }: { base: string; data: ModelList }) {
  const { data: limit, error: loadError, set } = useApi<SpendingLimit>(base);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [saved, setSaved] = useState(false);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const amount = String(form.get("spending_limit") ?? "").trim();
    setBusy(true);
    setError(null);
    setSaved(false);
    try {
      set(
        await api<SpendingLimit>(base, {
          method: "PUT",
          body: JSON.stringify({
            limit: amount || null,
            stops: form.get("spending_stops") === "on",
          }),
        }),
      );
      setSaved(true);
    } catch (reason) {
      setError(asApiError(reason).message);
    }
    setBusy(false);
  }

  if (loadError) return <ErrorNotice>{loadError.message}</ErrorNotice>;
  if (!limit) return null;
  const serverUnpriced = [
    data.server_author_model && !data.server_author_priced,
    data.server_designer_model && !data.server_designer_priced,
  ].some(Boolean);
  const savedUnpriced = data.models.filter((model) => !model.priced);
  return (
    <Card
      title="Spending"
      action={
        <Link href="/settings/usage" className="text-xs font-medium text-accent-strong">
          Usage and limits
        </Link>
      }
    >
      <form
        onSubmit={submit}
        // Filled again when what is saved changes.
        key={`${limit.limit}:${limit.stops}`}
        className="flex max-w-[560px] flex-col gap-4"
      >
        <p className="m-0">
          Spent in {monthName(limit.month)}:{" "}
          <span className="font-medium text-ink">
            {formatMoney(limit.spent, limit.currency)}
          </span>
          {limit.uncounted_tokens
            ? `, and ${formatCount(limit.uncounted_tokens)} tokens by models with no price, which are not counted.`
            : "."}
        </p>
        <Field
          id="spending_limit"
          name="spending_limit"
          label={`Monthly limit, in ${limit.currency}`}
          inputMode="decimal"
          defaultValue={limit.limit === null ? undefined : String(Number(limit.limit))}
          placeholder="No limit"
          hint="For a calendar month, by UTC. Left empty, there is no limit."
        />
        <Checkbox
          id="spending_stops"
          label="Stop new runs and evaluations when the limit is reached"
          defaultChecked={limit.stops}
        />
        <p className="m-0 text-xs text-muted">
          Owners are told when spend passes 80% of the limit and when it reaches
          it. Work already going is never stopped. While new work is stopped at
          the limit, work that would use a model with no price is refused too:
          what it costs could not be counted.
        </p>
        {serverUnpriced || savedUnpriced.length > 0 ? (
          <p className="m-0 rounded-control bg-warning-soft px-3 py-2 text-xs text-warning">
            Not priced:{" "}
            {[
              ...(serverUnpriced ? ["the server's own model"] : []),
              ...savedUnpriced.map((model) => model.name),
            ].join(", ")}
            .{" "}
            {serverUnpriced
              ? "The server's model is priced by whoever runs the server, in its settings."
              : ""}
          </p>
        ) : null}
        {error ? <ErrorNotice>{error}</ErrorNotice> : null}
        <div className="flex items-center gap-3">
          <Button type="submit" kind="secondary" disabled={busy}>
            {busy ? "Saving…" : "Save limit"}
          </Button>
          <span role="status" className="text-xs text-success">
            {saved ? "Saved" : ""}
          </span>
        </div>
      </form>
    </Card>
  );
}

/** Settings → Model providers: the models this workspace's runs may use. */
export function Models() {
  const { workspace, isOwner } = useWorkspace();
  const base = workspace && isOwner ? `/workspaces/${workspace.id}/models` : undefined;
  const { data, error, reload, set } = useApi<ModelList>(
    base,
    // Keep refreshing while a test is in progress.
    (list) => list.models.some((model) => model.test_status === "testing"),
  );
  const [adding, setAdding] = useState(false);

  // Settings are the owner's. The page around this says so to everyone else.
  if (!base) return null;
  if (error) return <ErrorNotice>{error.message}</ErrorNotice>;
  if (!data) return <p className="m-0 text-muted">Loading…</p>;

  const none = data.models.length === 0;
  // With nothing saved yet the form is what the page is for, so it is open.
  const formOpen = data.can_save && (adding || none);

  return (
    <>
      <SectionHeading
        title="Model providers"
        lead="The models that write requirements, code and tests. Parts of your repository are sent to the model chosen for a run."
        action={
          data.can_save && !formOpen ? (
            <Button onClick={() => setAdding(true)}>Add model</Button>
          ) : null
        }
      />
      <p className="m-0 text-xs text-muted">
        Each key is stored encrypted, is sent only to its own endpoint, and is
        never shown again after it is saved.
      </p>

      {formOpen ? (
        <AddModel
          base={base}
          currency={data.currency}
          onCancel={none ? undefined : () => setAdding(false)}
          onSaved={() => {
            setAdding(false);
            reload();
          }}
        />
      ) : null}
      {data.can_save ? null : (
        <ErrorNotice>
          Models cannot be saved because this server has no encryption key.
          Whoever runs it must set ENCRYPTION_KEYS and restart it.
        </ErrorNotice>
      )}

      {none ? (
        <p className="m-0 text-muted">
          No models have been saved yet.
          {data.server_author_model
            ? ` Runs use the server's own (${data.server_author_model}).`
            : " A run needs one."}
        </p>
      ) : (
        <>
          {data.models.map((model) => (
            <ModelRow
              key={model.id}
              base={base}
              model={model}
              currency={data.currency}
              onChanged={reload}
            />
          ))}
          <Card title="Defaults">
            <Defaults base={base} data={data} onSaved={set} />
          </Card>
        </>
      )}
      <Spending base={`/workspaces/${workspace!.id}/spending-limit`} data={data} />
    </>
  );
}
