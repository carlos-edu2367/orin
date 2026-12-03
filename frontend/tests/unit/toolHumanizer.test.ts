import { describe, expect, it } from 'vitest'
import { approvalActionPhrase, humanizeToolName } from '../../src/lib/toolHumanizer'

describe('toolHumanizer (R-60)', () => {
  it('humanizes MCP qualified tool names into Server · Action', () => {
    expect(humanizeToolName('mcp__github__create_pull_request')).toBe('Github · Create Pull Request')
    expect(humanizeToolName('mcp__clickup__get_task_details')).toBe('Clickup · Get Task Details')
  })

  it('humanizes native internal and public tool names into pt-BR labels', () => {
    expect(humanizeToolName('read_file')).toBe('Ler arquivo')
    expect(humanizeToolName('edit_file')).toBe('Editar arquivo')
    expect(humanizeToolName('run_command')).toBe('Executar comando no terminal')
    expect(humanizeToolName('WebSearch')).toBe('Pesquisar na web')
    expect(humanizeToolName('')).toBe('Ferramenta')
  })

  it('builds clear pt-BR approval action phrases', () => {
    expect(approvalActionPhrase('edit_file', { path: 'src/app.ts' })).toBe('Editar o arquivo src/app.ts')
    expect(approvalActionPhrase('run_command', { command: 'npm test' })).toBe('Executar comando no terminal: npm test')
    expect(approvalActionPhrase('mcp__notion__append_block')).toBe('Executar Notion · Append Block')
  })
})
