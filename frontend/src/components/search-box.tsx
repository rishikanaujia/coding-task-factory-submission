"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import type { FormEvent } from "react";

import { SearchIcon } from "@/components/icons";

/** The address of the results for what was typed. */
export function searchHref(query: string): string {
  return `/search?q=${encodeURIComponent(query.trim())}`;
}

/**
 * Search, in the top bar of every page. Enter opens the results page; the
 * search itself happens there. On a narrow screen there is no room for a
 * box, so an icon leads to the results page, which has one.
 */
export function SearchBox() {
  const router = useRouter();

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const query = String(new FormData(event.currentTarget).get("q") ?? "").trim();
    if (query) router.push(searchHref(query));
  }

  return (
    <>
      <form
        role="search"
        onSubmit={submit}
        className="hidden h-[34px] items-center gap-2 rounded-control border border-line px-2.5 text-muted focus-within:border-accent lg:flex"
      >
        <SearchIcon size={16} />
        <input
          type="search"
          name="q"
          aria-label="Search"
          placeholder="Search repositories, runs, tasks"
          maxLength={200}
          className="w-60 border-0 bg-transparent text-ink outline-none placeholder:text-muted"
        />
      </form>
      <Link
        href="/search"
        aria-label="Search"
        title="Search"
        className="flex h-[34px] w-[34px] items-center justify-center rounded-control text-body hover:bg-subtle hover:text-ink lg:hidden"
      >
        <SearchIcon size={18} />
      </Link>
    </>
  );
}
