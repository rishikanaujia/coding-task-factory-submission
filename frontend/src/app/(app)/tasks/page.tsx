import { Suspense } from "react";
import type { Metadata } from "next";

import { TaskList } from "@/components/tasks/task-list";

export const metadata: Metadata = { title: "Tasks" };

export default function Page() {
  return (
    <Suspense fallback={null}>
      <TaskList />
    </Suspense>
  );
}
