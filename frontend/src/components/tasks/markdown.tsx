import ReactMarkdown, { type Components } from "react-markdown";

/**
 * A task's requirement, which is Markdown written by a model.
 *
 * It is untrusted content and is shown as text with structure, nothing more:
 * - HTML in it is not interpreted; a tag is shown as the characters typed.
 * - An image is not loaded. Its address would make the reader's browser call
 *   a server the model chose, so it is shown as a link with its text.
 * - A link is an ordinary link the reader may choose to follow. It opens in a
 *   new tab and tells the destination nothing about this page.
 */
const LINK = "text-accent underline break-all";

const components: Components = {
  h1: ({ children }) => (
    <h3 className="mt-5 mb-2 text-lg font-semibold text-ink first:mt-0">{children}</h3>
  ),
  h2: ({ children }) => (
    <h4 className="mt-5 mb-2 text-base font-semibold text-ink first:mt-0">
      {children}
    </h4>
  ),
  h3: ({ children }) => (
    <h5 className="mt-4 mb-1.5 font-semibold text-ink first:mt-0">{children}</h5>
  ),
  p: ({ children }) => <p className="my-2.5 first:mt-0 last:mb-0">{children}</p>,
  ul: ({ children }) => <ul className="my-2.5 list-disc pl-6">{children}</ul>,
  ol: ({ children }) => <ol className="my-2.5 list-decimal pl-6">{children}</ol>,
  li: ({ children }) => <li className="my-1">{children}</li>,
  blockquote: ({ children }) => (
    <blockquote className="my-2.5 border-l-2 border-line-strong pl-3 text-muted">
      {children}
    </blockquote>
  ),
  pre: ({ children }) => (
    <pre className="my-2.5 overflow-x-auto rounded-control bg-subtle p-3 font-mono text-xs">
      {children}
    </pre>
  ),
  code: ({ children }) => (
    <code className="rounded bg-subtle px-1 py-0.5 font-mono text-[0.9em] [pre_&]:bg-transparent [pre_&]:p-0">
      {children}
    </code>
  ),
  a: ({ href, children }) => (
    <a href={href} target="_blank" rel="noopener noreferrer nofollow" className={LINK}>
      {children}
    </a>
  ),
  // Never an <img>: see above.
  img: ({ src, alt }) =>
    typeof src === "string" && src ? (
      <a href={src} target="_blank" rel="noopener noreferrer nofollow" className={LINK}>
        {alt || "image"} (image, not loaded)
      </a>
    ) : (
      <span>{alt}</span>
    ),
};

export function Requirement({ text }: { text: string }) {
  return (
    <div className="text-body">
      <ReactMarkdown components={components}>{text}</ReactMarkdown>
    </div>
  );
}
