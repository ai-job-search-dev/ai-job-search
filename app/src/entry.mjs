// Worker entrypoint: the dashboard Worker plus the scheduled D1 backup
// Workflow class. OpenTofu uploads the bundle built from this module and
// declares the Workflow against D1BackupWorkflow.
import worker from "./worker.mjs";

export { D1BackupWorkflow } from "./backup-workflow.mjs";
export default worker;
