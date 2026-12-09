import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

const CLI_PATH = join(import.meta.dir, "../src/cli.ts");
const API_ORIGIN = "https://www.workingstudentjobs.de";

export interface CLIResult {
  stdout: string;
  stderr: string;
  exitCode: number;
}

export async function runCLI(args: string[], preload?: string): Promise<CLIResult> {
  const cmd = preload
    ? [process.execPath, "run", "--preload", preload, CLI_PATH, ...args]
    : [process.execPath, "run", CLI_PATH, ...args];
  const proc = Bun.spawn(cmd, { stdout: "pipe", stderr: "pipe" });
  const [stdout, stderr, exitCode] = await Promise.all([
    new Response(proc.stdout).text(),
    new Response(proc.stderr).text(),
    proc.exited,
  ]);
  return { stdout: stdout.trim(), stderr: stderr.trim(), exitCode };
}

export function parseJSON<T = unknown>(result: CLIResult): T {
  if (result.exitCode !== 0) {
    throw new Error(`CLI exited with code ${result.exitCode}. stderr: ${result.stderr}`);
  }
  try {
    return JSON.parse(result.stdout) as T;
  } catch {
    throw new Error(`Failed to parse JSON. stdout: ${result.stdout}\nstderr: ${result.stderr}`);
  }
}

export interface Served {
  status: number;
  body?: unknown;
  headers?: Record<string, string>;
}

/**
 * Run the CLI in a fresh process whose fetch is rerouted to a loopback server. Only requests to
 * the live API origin under /api/v1/ are rerouted; anything else throws before touching the network.
 * `route` gets the path+query of each request and returns what the fake API answers.
 */
export async function runWithFakeApi(
  args: string[],
  route: (pathAndQuery: string) => Served,
): Promise<CLIResult & { requests: string[] }> {
  const requests: string[] = [];
  const server = Bun.serve({
    hostname: "127.0.0.1",
    port: 0,
    fetch(request) {
      const u = new URL(request.url);
      const pq = u.pathname + u.search;
      requests.push(pq);
      const r = route(pq);
      return new Response(r.body === undefined ? null : JSON.stringify(r.body), {
        status: r.status,
        headers: { "Content-Type": "application/json", ...(r.headers ?? {}) },
      });
    },
  });
  const dir = mkdtempSync(join(tmpdir(), "wsj-cli-"));
  const preload = join(dir, "fetch.ts");
  writeFileSync(preload, `
    const originalFetch = globalThis.fetch;
    globalThis.fetch = (input, init) => {
      const url = input instanceof Request ? input.url : String(input);
      if (!url.startsWith(${JSON.stringify(API_ORIGIN + "/api/v1/")})) throw new Error("Unexpected request: " + url);
      const u = new URL(url);
      return originalFetch(${JSON.stringify(server.url.origin)} + u.pathname + u.search, init);
    };
  `);
  try {
    const res = await runCLI(args, preload);
    return { ...res, requests };
  } finally {
    server.stop(true);
    rmSync(dir, { recursive: true, force: true });
  }
}
