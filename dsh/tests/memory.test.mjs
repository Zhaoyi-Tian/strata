import assert from 'node:assert/strict'
import { mkdirSync, mkdtempSync, readFileSync, rmSync } from 'node:fs'
import { join, resolve } from 'node:path'
import { test } from 'node:test'
import { LlmAdapter, ToolCallId } from '@deepseek-ai/dsh-llm'
import { projectRoot, runEpisode } from '../run.mjs'

const root = resolve(process.env.STRATA_TEST_ROOT ?? join(projectRoot, 'dsh/node_modules/.cache/tests'))
mkdirSync(root, { recursive: true })
const rows = path => {
  const text = readFileSync(path, 'utf8').trim()
  return text ? text.split('\n').map(JSON.parse) : []
}

/** Always skips the day; memory writes get a small valid JSON answer that every mode tolerates. */
class Scripted extends LlmAdapter {
  step = 0
  async resolveModel(provider, model) {
    return { provider, id: model, name: model, context: { contextWindow: 1000000 },
      reasoning: { efforts: [{ id: 'low', name: 'Low' }] } }
  }
  async *stream(request) {
    assert.ok(!JSON.stringify(request).includes('source_layer'), 'evaluation truth never enters requests')
    const block = request.purpose === 'memory-write'
      ? { type: 'text', text: '{"facts": [], "memory": [], "operations": [], "entities": [], "edges": []}' }
      : { type: 'tool-call', id: ToolCallId(`m-${this.step++}`), name: 'strata_step', arguments: '{"action":"不做"}' }
    yield { type: 'block-start', index: 0, blockType: block.type }
    if (block.type === 'tool-call') yield { type: 'tool-call-delta', index: 0, id: block.id, name: block.name, argumentsDelta: block.arguments }
    else yield { type: 'text-delta', index: 0, text: block.text }
    yield { type: 'block-end', index: 0, block }
    yield { type: 'usage', usage: { inputTokens: 1000, outputTokens: 20 } }
    yield { type: 'finish', reason: { kind: block.type === 'tool-call' ? 'tool-calls' : 'stop' } }
  }
}

for (const mode of ['window', 'mem0', 'cogmem']) {
  test(`${mode}: memory snapshots line up with env steps`, async () => {
    const output = mkdtempSync(join(root, 'memory-'))
    try {
      const result = await runEpisode({
        model: { provider: 'scripted', maxOutputTokens: 1536, reasoningEffort: 'low' },
        output, config: join(projectRoot, 'config/dsh-smoke.toml'),
        // A tiny window so the 8-day smoke game evicts several times.
        context: { mode, memory: { recentTokens: 600, viewTokens: 300, liveTokens: 200 }, window: { recentTokens: 600 } },
      }, { setup(ctx) { ctx.inject(['llm'], child => child.llm.registerAdapter(['scripted'], new Scripted())) } })
      assert.equal(result.eval_completed, true, result.error)
      assert.equal(result.daysPlayed, 8)
      assert.equal(result.memoryCalls > 0, mode !== 'window', 'only LLM-backed modes make memory-write calls')
      assert.equal(result.callsByPurpose['memory-write'] ?? 0, result.memoryCalls)
      const dumps = rows(join(result.runDir, 'memory.jsonl'))
      const env = rows(join(result.runDir, 'env.jsonl')).filter(row => row.kind === 'step')
      assert.ok(dumps.length >= env.length, 'one snapshot per request at least')
      assert.ok(dumps.every(row => row.mode === mode))
      assert.ok(dumps.every((row, i) => i === 0 || row.envStep >= dumps[i - 1].envStep), 'envStep never goes back')
      assert.ok(dumps.at(-1).envStep <= env.length)
      assert.ok(dumps.some(row => row.evicted?.length || row.evicted > 0), 'the tiny window actually evicts')
    } finally { rmSync(output, { recursive: true, force: true }) }
  })
}
