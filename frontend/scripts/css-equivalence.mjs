#!/usr/bin/env node
import console from 'node:console'
import { mkdirSync, writeFileSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import process from 'node:process'
import { runCapture } from './css-equivalence/collector.mjs'
import { formatCoverageReport, runCoverage } from './css-equivalence/coverage.mjs'
import { diffCapturePaths, formatDiffReport, loadExceptions } from './css-equivalence/diff.mjs'
import { SCREENS } from './css-equivalence/screens.mjs'
import { compareStaticCssPaths, formatStaticReport } from './css-equivalence/static.mjs'

function printUsage() {
  console.log(`Uso: node scripts/css-equivalence.mjs <comando> [opcoes]

Comandos:
  capture --root <frontend> --out <arquivo-ou-pasta> [--screens a,b] [--quick | --set extra] [--resume] [--port N] [--inject-css <css-ou-arquivo>]
  diff <base> <atual> [--screens a,b] [--allow <excecoes.json>] [--out <relatorio.json>]
  static <css-base> <css-atual> [--out <relatorio.json>]
  coverage --root <frontend> --parts <parts.json> [--screens a,b] [--port N] [--out <relatorio.json>]
  screens

Telas disponiveis (${SCREENS.length}):
  ${SCREENS.map((s) => s.id).join(', ')}
`)
}

/**
 * Simple CLI argument parser supporting `--flag value`, `--flag=value`, boolean flags and positionals.
 * @param {string[]} argv
 */
function parseArgs(argv) {
  const positionals = []
  /** @type {Record<string, string | boolean>} */
  const flags = {}
  const booleanFlags = new Set(['quick', 'resume', 'help', 'h'])

  for (let i = 0; i < argv.length; i += 1) {
    const token = argv[i]
    if (token.startsWith('--')) {
      const eqIdx = token.indexOf('=')
      if (eqIdx !== -1) {
        flags[token.slice(2, eqIdx)] = token.slice(eqIdx + 1)
      } else {
        const name = token.slice(2)
        if (booleanFlags.has(name)) {
          flags[name] = true
        } else {
          const next = argv[i + 1]
          if (next === undefined || next.startsWith('--')) {
            flags[name] = true
          } else {
            flags[name] = next
            i += 1
          }
        }
      }
    } else if (token === '-h') {
      flags.help = true
    } else {
      positionals.push(token)
    }
  }
  return { positionals, flags }
}

async function main() {
  const [command, ...rest] = process.argv.slice(2)
  if (!command || command === '--help' || command === '-h' || command === 'help') {
    printUsage()
    process.exit(0)
  }

  const { positionals, flags } = parseArgs(rest)
  if (flags.help) {
    printUsage()
    process.exit(0)
  }

  if (command === 'screens') {
    for (const s of SCREENS) {
      console.log(`${s.id}\t${s.path}\t${s.label}`)
    }
    return
  }

  if (command === 'capture') {
    const root = typeof flags.root === 'string' ? flags.root : null
    const out = typeof flags.out === 'string' ? flags.out : null
    if (!root || !out) {
      console.error('Erro: capture exige --root <frontend> e --out <arquivo-ou-pasta>.')
      process.exit(2)
    }
    const port = typeof flags.port === 'string' ? Number(flags.port) : undefined
    if (port !== undefined && (!Number.isInteger(port) || port <= 0)) {
      console.error(`Erro: porta invalida "${flags.port}".`)
      process.exit(2)
    }
    if (flags.set !== undefined && flags.set !== 'default' && flags.set !== 'extra') {
      console.error(`Erro: --set aceita default ou extra, nao "${flags.set}".`)
      process.exit(2)
    }
    const result = await runCapture({
      root,
      set: flags.set,
      out,
      screens: typeof flags.screens === 'string' ? flags.screens : undefined,
      quick: Boolean(flags.quick),
      resume: Boolean(flags.resume),
      port,
      injectCss: typeof flags['inject-css'] === 'string' ? flags['inject-css'] : null,
      onProgress: (msg) => console.log(msg),
    })
    console.log(
      `Captura concluida em ${result.outPath} (${result.meta.screenCount} telas, ${result.meta.combinationCount} combinacoes, ${result.meta.totalElementsCaptured} elementos, ${result.meta.totalPseudosCaptured} pseudos, ${result.meta.totalUniqueStyles} estilos unicos, ${(result.meta.durationMs / 1000).toFixed(1)}s).`,
    )
    return
  }

  if (command === 'diff') {
    const [basePath, currPath] = positionals
    if (!basePath || !currPath) {
      console.error('Erro: diff exige <base> e <atual>.')
      process.exit(2)
    }
    const allowPath = typeof flags.allow === 'string' ? flags.allow : null
    const exceptions = loadExceptions(allowPath ? resolve(allowPath) : null)
    const only = typeof flags.screens === 'string' ? flags.screens.split(',').map((id) => id.trim()).filter(Boolean) : null
    const result = diffCapturePaths(resolve(basePath), resolve(currPath), exceptions, only)

    if (typeof flags.out === 'string') {
      const reportPath = resolve(flags.out)
      mkdirSync(dirname(reportPath), { recursive: true })
      writeFileSync(reportPath, JSON.stringify(result, null, 2))
    }

    console.log(formatDiffReport(result))
    if (result.hasUnallowedDiffs) {
      process.exit(1)
    }
    return
  }

  if (command === 'static') {
    const [baseCssPath, currCssPath] = positionals
    if (!baseCssPath || !currCssPath) {
      console.error('Erro: static exige <css-base> e <css-atual>.')
      process.exit(2)
    }
    const result = compareStaticCssPaths(resolve(baseCssPath), resolve(currCssPath))
    if (typeof flags.out === 'string') {
      const reportPath = resolve(flags.out)
      mkdirSync(dirname(reportPath), { recursive: true })
      writeFileSync(reportPath, JSON.stringify(result, null, 2))
    }
    console.log(formatStaticReport(result))
    if (result.hasDiffs) {
      process.exit(1)
    }
    return
  }

  if (command === 'coverage') {
    const root = typeof flags.root === 'string' ? flags.root : null
    const partsPath = typeof flags.parts === 'string' ? flags.parts : null
    if (!root || !partsPath) {
      console.error('Erro: coverage exige --root <frontend> e --parts <parts.json>.')
      process.exit(2)
    }
    const port = typeof flags.port === 'string' ? Number(flags.port) : undefined
    const report = await runCoverage({
      root,
      partsPath,
      screens: typeof flags.screens === 'string' ? flags.screens : undefined,
      port,
      out: typeof flags.out === 'string' ? flags.out : undefined,
      onProgress: (msg) => console.log(msg),
    })
    console.log(formatCoverageReport(report))
    return
  }

  console.error(`Comando desconhecido: "${command}".`)
  printUsage()
  process.exit(2)
}

main().catch((err) => {
  console.error(err instanceof Error ? err.stack || err.message : String(err))
  process.exit(1)
})
