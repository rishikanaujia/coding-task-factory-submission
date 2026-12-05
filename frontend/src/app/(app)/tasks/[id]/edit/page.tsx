import { Suspense } from "react";
import type { Metadata } from "next";

import { TaskEditForm } from "@/components/tasks/task-edit-form";

export const metadata: Metadata = { title: "Edit task" };

// The form reads the task, and the edit being corrected if there is one, in
// the browser.
export default function Page() {
  return (
    <Suspense fallback={null}>
      <TaskEditForm />
    </Suspense>
  );
}
