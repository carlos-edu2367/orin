import type { ApiClient, MutationIntent } from './client'
import { invalidResponseError } from './errors'

export const DEFAULT_CLI_MAX_PROCESSES = 24

export type AgentRuntimeSettings = {
  max_iterations: number | null
  subagent_max_iterations?: number | null
  cli_max_processes?: number | null
  effective_cli_max_processes?: number | null
}

function parseOptionalPositiveInt(value: unknown): number | null | undefined {
  if (value === undefined) return undefined
  if (value === null) return null
  if (typeof value !== 'number' || !Number.isInteger(value) || value < 1) {
    throw invalidResponseError()
  }
  return value
}

function parseRuntimeSettings(value: unknown): AgentRuntimeSettings {
  if (!value || typeof value !== 'object' || Array.isArray(value)) throw invalidResponseError()
  const record = value as Record<string, unknown>
  const maxIterations = record.max_iterations
  if (maxIterations !== null && (typeof maxIterations !== 'number' || !Number.isInteger(maxIterations) || maxIterations < 1)) throw invalidResponseError()
  const subagentMaxIterations = parseOptionalPositiveInt(record.subagent_max_iterations)
  const cliMaxProcesses = parseOptionalPositiveInt(record.cli_max_processes)
  const effectiveCliMaxProcesses = parseOptionalPositiveInt(record.effective_cli_max_processes)
  return {
    max_iterations: maxIterations,
    ...(subagentMaxIterations !== undefined ? { subagent_max_iterations: subagentMaxIterations } : {}),
    ...(cliMaxProcesses !== undefined ? { cli_max_processes: cliMaxProcesses } : {}),
    ...(effectiveCliMaxProcesses !== undefined ? { effective_cli_max_processes: effectiveCliMaxProcesses } : {}),
  }
}

export function getAgentRuntimeSettings(client: ApiClient, signal?: AbortSignal): Promise<AgentRuntimeSettings> {
  return client.request({ path: '/v1/runtime/settings', signal, parse: parseRuntimeSettings })
}

export function setAgentRuntimeSettings(
  client: ApiClient,
  maxIterations: number | null,
  subagentMaxIterations?: number | null,
  intent: MutationIntent = client.createMutationIntent(),
  cliMaxProcesses?: number | null,
): Promise<AgentRuntimeSettings> {
  const body: Record<string, unknown> = { max_iterations: maxIterations }
  if (subagentMaxIterations !== undefined) {
    body.subagent_max_iterations = subagentMaxIterations
  }
  if (cliMaxProcesses !== undefined) {
    body.cli_max_processes = cliMaxProcesses
  }
  return client.request({ path: '/v1/runtime/settings', method: 'PUT', body, intent, parse: parseRuntimeSettings })
}
