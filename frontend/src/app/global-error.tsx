"use client";

/**
 * The last resort, when even the root layout fails. It replaces the whole
 * document and gets none of the application's styles, so it is plain.
 */
export default function GlobalError({ retry }: { error: unknown; retry: () => void }) {
  return (
    <html lang="en">
      <body
        style={{
          fontFamily: "system-ui, sans-serif",
          textAlign: "center",
          padding: "20vh 16px",
          color: "#252a30",
        }}
      >
        <h1 style={{ fontSize: 22 }}>Something went wrong</h1>
        <p>The page could not be shown. Nothing was changed.</p>
        <button type="button" onClick={() => retry()}>
          Try again
        </button>
      </body>
    </html>
  );
}
