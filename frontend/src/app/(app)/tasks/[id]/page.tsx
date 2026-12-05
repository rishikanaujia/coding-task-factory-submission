import { Suspense } from "react";
import type { Metadata } from "next";

import { TaskDetail } from "@/components/tasks/task-detail";

export const metadata: Metadata = { title: "Task" };

// The task is read in the browser, from the address bar.
export default function Page() {
  return (
    <Suspense fallback={null}>
      <TaskDetail />
    </Suspense>
  );
}
