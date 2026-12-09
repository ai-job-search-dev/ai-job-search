// Cloudflare Workflow entrypoint for the daily D1 backup. All testable logic
// lives in backup.mjs; this thin wrapper only supplies the runtime's step API.
import { WorkflowEntrypoint } from "cloudflare:workers";
import { runD1Backup } from "./backup.mjs";

export class D1BackupWorkflow extends WorkflowEntrypoint {
  async run(event, step) {
    return runD1Backup({ env: this.env, step, event });
  }
}
