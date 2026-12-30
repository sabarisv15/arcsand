/**
 * Zero-dependency TypeScript / Node 20+ client for the ArcSand v1 HTTP + SSE API.
 * Designed for direct integration with Arc Harness v2.7.0 plugins and ArcNave services.
 */

import { randomUUID } from "node:crypto"

export interface ArcSandClientOptions {
  apiUrl: string
  apiToken: string
}

export interface MountSpec {
  source: string
  target: string
  read_only?: boolean
}

export interface CreateSandboxOptions {
  template?: string
  name?: string
  metadata?: Record<string, string>
  env?: Record<string, string>
  mounts?: MountSpec[]
  resources?: { vcpu?: number; memory_mib?: number; disk_mib?: number }
  idle_timeout?: string
}

export interface CommandResult {
  session_id: string
  process_id: string
  exit_code: number
  exit_status: string
  stdout: Buffer
  stderr: Buffer
  output_truncated: boolean
}

export class ArcSandClient {
  private readonly apiUrl: string
  private readonly apiToken: string

  constructor(opts: ArcSandClientOptions) {
    this.apiUrl = opts.apiUrl.replace(/\/+$/, "")
    this.apiToken = opts.apiToken
  }

  private async request<T>(
    method: string,
    path: string,
    body?: unknown,
    idempotencyKey?: string,
  ): Promise<T> {
    const headers: Record<string, string> = {
      Authorization: `Bearer ${this.apiToken}`,
      Accept: "application/json",
    }
    if (body !== undefined) headers["Content-Type"] = "application/json"
    if (idempotencyKey) headers["Idempotency-Key"] = idempotencyKey

    const res = await fetch(`${this.apiUrl}${path}`, {
      method,
      headers,
      body: body !== undefined ? JSON.stringify(body) : undefined,
      redirect: "error",
    })
    if (!res.ok) {
      throw new Error(`${method} ${path} -> HTTP ${res.status}: ${await res.text()}`)
    }
    return (await res.json()) as T
  }

  async waitOperation(operationId: string, timeoutMs = 120_000): Promise<void> {
    const deadline = Date.now() + timeoutMs
    while (true) {
      const op = await this.request<{ state: string; error?: unknown }>("GET", `/v1/operations/${operationId}`)
      if (op.state === "succeeded") return
      if (["failed", "canceled", "expired"].includes(op.state)) {
        throw new Error(`Operation ${operationId} ended in ${op.state}: ${JSON.stringify(op.error)}`)
      }
      if (Date.now() >= deadline) throw new Error(`Timed out waiting for operation ${operationId}`)
      await new Promise((r) => setTimeout(r, 100))
    }
  }

  async createSandbox(opts: CreateSandboxOptions = {}): Promise<{ sandbox_id: string; state: string; template_digest: string }> {
    const created = await this.request<{ sandbox_id: string; operation_id: string }>(
      "POST",
      "/v1/sandboxes",
      { template: "arcsand-general:latest", ...opts },
      `create-${randomUUID()}`,
    )
    await this.waitOperation(created.operation_id)
    return this.request("GET", `/v1/sandboxes/${created.sandbox_id}`)
  }

  async runCommand(
    sandboxId: string,
    command: string[],
    opts: { cwd?: string; env?: Record<string, string>; timeout?: string } = {},
  ): Promise<CommandResult> {
    const created = await this.request<{
      session_id: string
      process_id: string
      attach: { events_url: string; token: string }
    }>(
      "POST",
      `/v1/sandboxes/${sandboxId}/commands`,
      { command, ...opts },
      `cmd-${randomUUID()}`,
    )

    const expectedPath = `/v1/sessions/${created.session_id}/events`
    if (created.attach.events_url !== expectedPath) {
      throw new Error(`Unexpected events_url: ${created.attach.events_url}`)
    }

    const res = await fetch(`${this.apiUrl}${expectedPath}`, {
      headers: {
        Authorization: `Bearer ${created.attach.token}`,
        Accept: "text/event-stream",
      },
      redirect: "error",
    })
    if (!res.ok || !res.body) {
      throw new Error(`Attach stream failed: HTTP ${res.status}`)
    }

    const stdoutChunks: Buffer[] = []
    const stderrChunks: Buffer[] = []
    let exitCode: number | null = null
    let exitStatus = "unknown"
    let outputTruncated = false

    const reader = res.body.getReader()
    const decoder = new TextDecoder()
    let pending = ""
    while (true) {
      const { value, done } = await reader.read()
      if (done) break
      pending += decoder.decode(value, { stream: true })
      const blocks = pending.split(/\r?\n\r?\n/)
      pending = blocks.pop() ?? ""
      for (const block of blocks) {
        const dataLines = block
          .split(/\r?\n/)
          .filter((l) => l.startsWith("data:"))
          .map((l) => l.slice(5).trimStart())
        if (!dataLines.length) continue
        const frame = JSON.parse(dataLines.join("\n"))
        if (frame.type === "stdout") stdoutChunks.push(Buffer.from(frame.data_base64, "base64"))
        else if (frame.type === "stderr") stderrChunks.push(Buffer.from(frame.data_base64, "base64"))
        else if (frame.type === "process_exited") {
          exitCode = Number(frame.exit_code)
          exitStatus = String(frame.exit_status ?? "completed")
          outputTruncated = Boolean(frame.output_truncated)
        } else if (frame.type === "error") {
          throw new Error(`Stream error: ${JSON.stringify(frame)}`)
        }
      }
    }

    if (exitCode === null) throw new Error("Stream ended without process_exited event")
    return {
      session_id: created.session_id,
      process_id: created.process_id,
      exit_code: exitCode,
      exit_status: exitStatus,
      stdout: Buffer.concat(stdoutChunks),
      stderr: Buffer.concat(stderrChunks),
      output_truncated: outputTruncated,
    }
  }

  async pause(sandboxId: string): Promise<void> {
    const res = await this.request<{ operation_id: string }>("POST", `/v1/sandboxes/${sandboxId}:pause`, undefined, `pause-${randomUUID()}`)
    await this.waitOperation(res.operation_id)
  }

  async suspend(sandboxId: string): Promise<void> {
    const res = await this.request<{ operation_id: string }>("POST", `/v1/sandboxes/${sandboxId}:suspend`, undefined, `suspend-${randomUUID()}`)
    await this.waitOperation(res.operation_id)
  }

  async wake(sandboxId: string): Promise<void> {
    const res = await this.request<{ operation_id: string }>("POST", `/v1/sandboxes/${sandboxId}:wake`, undefined, `wake-${randomUUID()}`)
    await this.waitOperation(res.operation_id)
  }

  async deleteSandbox(sandboxId: string): Promise<void> {
    const res = await this.request<{ operation_id: string }>("DELETE", `/v1/sandboxes/${sandboxId}`, undefined, `del-${randomUUID()}`)
    await this.waitOperation(res.operation_id)
  }
}
