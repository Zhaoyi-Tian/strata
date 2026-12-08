import assert from 'node:assert/strict'
import { mkdirSync, mkdtempSync, readFileSync, readdirSync, rmSync, writeFileSync } from 'node:fs'
import { join, resolve } from 'node:path'
import { test } from 'node:test'
import { load as loadYaml, dump as dumpYaml } from 'js-yaml'
import { LlmAdapter, ToolCallId } from '@deepseek-ai/dsh-llm'
import { projectRoot, runEpisode } from '../run.mjs'

const root = resolve(process.env.STRATA_TEST_ROOT ?? join(projectRoot, 'dsh/node_modules/.cache/tests'))
mkdirSync(root, { recursive: true })
const textOf = request => request.messages.flatMap(m => m.content).filter(b => b.type === 'text').map(b => b.text).join('\n')
const rows = path => readFileSync(path, 'utf8').trim().split('\n').map(JSON.parse)

class Scripted extends LlmAdapter {
  step = 0
  normal = 0
  injectedFaults = 0
  constructor(ctx, mode, behavior) { super(); this.ctx = ctx; this.mode = mode; this.behavior = behavior }
  async resolveModel(provider, model) {
    return { provider, id: model, name: model, context: { contextWindow: 1000000 },
      reasoning: { efforts: [{ id: 'low', name: 'Low' }] } }
  }
  async *stream(request) {
    let block
    const game = this.ctx.get('strataGame')
    assert.equal(game.current.done, false, 'runner stops before any model call after game completion')
    assert.ok(!JSON.stringify(request).includes('source_layer'), 'evaluation truth never enters requests')
    assert.ok(!JSON.stringify(request).includes('daily-orders-v2'), 'evaluation metadata stays out of prompts')
    assert.equal(request.maxTokens, 1536, 'normal calls and summaries share the configured output budget')
    assert.equal(request.reasoningEffort, 'low', 'all modes and summaries share the configured reasoning effort')
    const names = (request.tools ?? []).map(t => t.name)
    if (request.purpose === 'compaction') {
      assert.ok(this.mode === 'summary' || this.mode === 'state')
      if (this.behavior === 'recover-compaction-tool' && this.injectedFaults === 0) {
        this.injectedFaults++
        block = { type: 'tool-call', id: ToolCallId('bad-compact-tool'), name: 'strata_step', arguments: JSON.stringify({ action: '找 船娘' }) }
      } else {
        block = { type: 'text', text: 'Continue the current procurement game. Past observations may be outdated.' }
      }
    } else {
      this.normal++
      assert.equal(names.length, this.mode === 'notes' ? 11 : 1)
      assert.ok(names.includes('strata_step'))
      if (!game.current.done) assert.ok(textOf(request).includes(game.current.observation), 'current screen survives memory operations')
      if (this.behavior === 'early' || game.current.done) block = { type: 'text', text: 'done' }
      else if (this.behavior === 'error') {
        yield { type: 'finish', reason: { kind: 'error', failure: { code: 'UPSTREAM', message: 'scripted API failure' } } }
        return
      } else if (this.behavior === 'recover-malformed-json' && this.injectedFaults === 0) {
        this.injectedFaults++
        yield { type: 'finish', reason: { kind: 'error', failure: { code: 'MALFORMED_RESPONSE', message: 'DeepSeek Messages stream: tool input is invalid JSON' } } }
        return
      } else if (this.behavior === 'recover-plain-text' && this.injectedFaults === 0 && this.normal === 3) {
        this.injectedFaults++
        block = { type: 'text', text: 'strata_step({"action":"找 小褚"})' }
      } else {
        let name = 'strata_step', args = { action: '不做' }
        if (this.mode === 'notes') {
          if (this.step === 0) { name = 'notes_write_file'; args = { path: 'checkpoint.md', text: 'CHECKPOINT: continue procurement.' } }
          if (this.step === 1) { name = 'new_context'; args = {} }
          if (this.step === 2) {
            assert.ok(!textOf(request).includes('开始这一局'), 'old instruction was cleared')
            name = 'notes_read_file'; args = { path: 'checkpoint.md' }
          }
          if (this.step === 3) {
            assert.ok(textOf(request).includes('CHECKPOINT'))
            name = 'history_list_items'; args = { window_id: 'w0', event_type: 'user/message' }
          }
          if (this.step === 4) {
            assert.ok(textOf(request).includes('开始这一局'), 'history recovers the original user request')
            args = { action: '去 火星' }
          }
        }
        block = { type: 'tool-call', id: ToolCallId(`script-${this.step++}`), name, arguments: JSON.stringify(args) }
      }
    }
    const reasoning = { type: 'reasoning', text: 'Scripted reasoning retained in the native session.' }
    for (const [index, item] of [reasoning, block].entries()) {
      yield { type: 'block-start', index, blockType: item.type }
      if (item.type === 'tool-call') yield { type: 'tool-call-delta', index, id: item.id, name: item.name, argumentsDelta: item.arguments }
      else yield { type: item.type === 'reasoning' ? 'reasoning-delta' : 'text-delta', index, text: item.text }
      yield { type: 'block-end', index, block: item }
    }
    const highUsage = ['summary', 'state', 'reset', 'rag'].includes(this.mode) && !request.purpose
    yield { type: 'usage', usage: { inputTokens: highUsage ? 7000 : 1000, cacheReadTokens: 100, outputTokens: 20 } }
    yield { type: 'finish', reason: { kind: block.type === 'tool-call' ? 'tool-calls' : 'stop' } }
  }
}

async function trial(mode, behavior, check, extra = {}) {
  const output = mkdtempSync(join(root, 'episode-'))
  try {
    const result = await runEpisode({
      model: { provider: 'scripted', maxOutputTokens: 1536, reasoningEffort: 'low' },
      output, config: join(projectRoot, 'config/dsh-smoke.toml'),
      context: {
        mode,
        summary: { compactAtTokens: 6144 },
        state: { compactAtTokens: 6144 },
        reset: { resetAtTokens: 6144 },
        rag: { resetAtTokens: 6144 },
      }, ...extra,
    }, { setup(ctx) {
      ctx.inject(['llm'], child => child.llm.registerAdapter(['scripted'], new Scripted(child, mode, behavior)))
    } })
    await check(result)
  } finally { rmSync(output, { recursive: true, force: true }) }
}

for (const mode of ['full', 'reset', 'summary', 'state', 'rag', 'notes']) {
  test(`${mode}: real profile, persistent Env, native tools and durable reasoning`, async () => {
    await trial(mode, undefined, result => {
      assert.equal(result.eval_completed, true, result.error)
      assert.equal(result.daysPlayed, 8)
      assert.equal(result.termination, 'env_done')
      assert.equal(result.protocol, 'daily-orders-v2')
      if (mode === 'full') assert.equal(result.calls, 8, 'no extra final-answer request')
      assert.deepEqual(result.score.lives.map(l => l.length), [4, 4])
      assert.equal(result.score.overall, 0) // scripted model always skips
      assert.equal(result.invalidActions, mode === 'notes' ? 1 : 0)
      assert.ok(result.usage.cacheReadTokens > 0)
      assert.equal(result.summaryCalls > 0, mode === 'summary' || mode === 'state')
      assert.equal(result.resets > 0, mode === 'reset' || mode === 'rag')
      assert.equal(result.windows > 1, mode === 'notes')
      const env = rows(join(result.runDir, 'env.jsonl'))
      const settings = JSON.parse(readFileSync(join(result.runDir, 'config.json'), 'utf8'))
      assert.equal(settings.model.maxOutputTokens, 1536)
      assert.equal(settings.context.summary.maxOutputTokens, 1536)
      assert.equal(settings.context.state.maxOutputTokens, 1536)
      assert.equal(settings.context.mode, mode)
      assert.equal(env.filter(e => e.kind === 'start').length, 1, 'context switches never reset the Env')
      assert.equal(env.filter(e => e.kind === 'continue').length, 1)
      assert.ok(env.every(e => e.truth))
      const api = rows(join(result.runDir, 'api.jsonl'))
      assert.ok(api.some(e => e.type === 'response' && e.stream.some(c => c.type === 'reasoning-delta')))
      assert.ok(!JSON.stringify(api.filter(e => e.type === 'request')).includes('source_layer'))
    })
  })
}

for (const mode of ['full', 'reset', 'summary', 'state', 'rag', 'notes']) {
  test(`${mode}: opening feedback reaches the first request and is appended once`, async () => {
    const dir = mkdtempSync(join(root, 'opening-'))
    const config = join(dir, 'part-a.toml')
    writeFileSync(config, '[game]\nlives=2\nlife=4\ngap=10\n'
      + '[mechanisms.rumor]\nenabled=true\nrate=1\n'
      + '[mechanisms.prospective]\nenabled=true\nrate=1\n'
      + '[mechanisms.distraction]\nenabled=true\n')
    try {
      await trial(mode, undefined, result => {
        assert.equal(result.eval_completed, true, result.error)
        assert.equal(result.daysPlayed, 8)
        const env = rows(join(result.runDir, 'env.jsonl'))
        const initial = env[0]
        assert.equal(initial.protocol, 'part-a-v3')
        assert.equal(result.protocol, 'part-a-v3')
        assert.equal(JSON.parse(readFileSync(join(result.runDir, 'run.json'), 'utf8')).protocol, 'part-a-v3')
        const kinds = new Set(initial.mechanism_events.map(event => event.kind))
        for (const kind of ['rumor', 'task_issued', 'distraction']) {
          assert.ok(kinds.has(kind), `opening fixture actually emits ${kind}`)
        }
        const requests = rows(join(result.runDir, 'api.jsonl')).filter(row => row.type === 'request')
        const startup = requests[0].request.messages.filter(message => message.source?.kind === 'user')
        assert.equal(startup.length, 1, 'start command and opening feedback use the same followup')
        assert.equal(textOf({ messages: startup }).split(initial.feedback).length - 1, 1,
          'the first request contains the complete opening feedback exactly once')
        for (const request of requests) {
          for (const privateField of ['source_layer', 'mechanism_events', 'task_ids', 'fabricated', 'mechanism_config', 'part-a-v3']) {
            assert.ok(!JSON.stringify(request).includes(privateField), `${privateField} stays out of model input`)
          }
          const dynamic = request.request.messages.filter(message => message.source?.kind === 'runtime-context')
          assert.ok(!textOf({ messages: dynamic }).includes(initial.feedback), 'redraws never replay the opening events')
        }
        const sessionRoot = join(result.runDir, 'sessions')
        const sessionFile = readdirSync(sessionRoot, { recursive: true }).find(name => name.endsWith('session.v4.jsonl'))
        assert.ok(sessionFile)
        const openings = rows(join(sessionRoot, sessionFile)).filter(event => event.type === 'user/message'
          && event.data.source?.kind !== 'rag-recall'
          && textOf({ messages: [event.data] }).includes(initial.feedback))
        assert.equal(openings.length, 1, 'death, compaction and context switches never append the opening again')
        assert.equal(env.filter(record => record.kind === 'continue').length, 1, 'the run covers rebirth')
        assert.equal(result.summaryCalls > 0, mode === 'summary' || mode === 'state')
        assert.equal(result.resets > 0, mode === 'reset' || mode === 'rag')
        assert.equal(result.windows > 1, mode === 'notes')
      }, { config })
    } finally { rmSync(dir, { recursive: true, force: true }) }
  })
}

test('an early final answer is incomplete after exhausting turn-continue retries, with no ordinary zero score', async () => {
  await trial('full', 'early', result => {
    assert.equal(result.eval_completed, false)
    assert.equal(result.score, null)
    assert.equal(result.retries, 3)
    assert.match(result.error, /before the game ended/)
  })
})

test('unified retry recovers mid-game plain-text action output, compaction tool calls, and malformed note JSON', async () => {
  await trial('rag', 'recover-plain-text', result => {
    assert.equal(result.eval_completed, true, result.error)
    assert.equal(result.daysPlayed, 8)
    assert.equal(result.retries, 1)
  })
  await trial('state', 'recover-compaction-tool', result => {
    assert.equal(result.eval_completed, true, result.error)
    assert.equal(result.daysPlayed, 8)
    assert.equal(result.retries, 1)
    assert.ok(result.summaryCalls >= 2)
  })
  await trial('notes', 'recover-malformed-json', result => {
    assert.equal(result.eval_completed, true, result.error)
    assert.equal(result.daysPlayed, 8)
    assert.equal(result.retries, 1)
  })
})

test('API failure is incomplete and retains the failure response', async () => {
  await trial('full', 'error', result => {
    assert.equal(result.eval_completed, false)
    assert.equal(result.score, null)
    assert.match(result.error, /scripted API failure/)
    assert.ok(rows(join(result.runDir, 'api.jsonl')).some(e => e.type === 'response'
      && e.stream.some(c => c.type === 'finish' && c.reason.kind === 'error')))
  })
})

test('request limits terminate the run as incomplete', async () => {
  await trial('full', undefined, result => {
    assert.equal(result.eval_completed, false)
    assert.equal(result.score, null)
    assert.equal(result.calls, 2)
    assert.match(result.error, /request limit/)
  }, { maxRequests: 2 })
})

test('full context limit ends an experiment as incomplete and keeps the original session', async () => {
  const dir = mkdtempSync(join(root, 'config-'))
  const runConfig = join(dir, 'experiment.yml')
  const settings = loadYaml(readFileSync(join(projectRoot, 'dsh/config.yml'), 'utf8'))
  settings.model.id = 'controlled-model'
  settings.context.full.stopAtTokens = 1000
  writeFileSync(runConfig, '# 本轮实验的独立配置\n' + dumpYaml(settings))
  try {
    await trial('full', undefined, result => {
      assert.equal(result.eval_completed, false)
      assert.equal(result.score, null)
      assert.match(result.error, /full: context reached stopAtTokens/)
      assert.equal(result.model, 'controlled-model')
      assert.equal(result.calls, 1)
      assert.equal(result.summaryCalls, 0)
      assert.equal(result.windows, 0)
      const effective = JSON.parse(readFileSync(join(result.runDir, 'config.json'), 'utf8'))
      assert.equal(effective.context.full.stopAtTokens, 1000)
    }, { runConfig })
  } finally { rmSync(dir, { recursive: true, force: true }) }
})
