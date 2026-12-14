import { expect, mock, test } from 'claude-code/testing'

const messages = [
  {
    role: 'user',
    text: 'Build the snapshot compact mod. Marker SNAP_TEST_1.',
    toolUses: [],
  },
  {
    role: 'assistant',
    text: 'Reading the project files.',
    toolUses: [
      {
        tool_use_id: 'tool-1',
        tool: 'Read',
        input: { file_path: 'README.md' },
        text: 'README contents',
      },
    ],
  },
  {
    role: 'user',
    text: 'Continue with the implementation.',
    toolUses: [],
  },
]

const BUILDER_MESSAGES = JSON.stringify({
  messages: [
    {
      role: 'user',
      text: '[SESSION SNAPSHOT — compaction replacement]\n\nSNAP_TEST_1',
      toolUses: [],
    },
  ],
})

function stubBridge(on, options: {
  stdout?: string
  exists?: boolean
  onRun?: (e: any) => void
} = {}) {
  const stdout = options.stdout ?? BUILDER_MESSAGES
  on('session.id', () => ({ value: 'test-session' }))
  on('session.usage', () => ({
    value: { startedAt: 0, context: { window: 200000 }, rateLimits: [] },
  }))
  mock.env(on, { HOME: '/tmp/snapshot-test-home' })
  on('fs.write', () => ({ value: undefined }))
  on('fs.exists', () => ({ value: options.exists ?? true }))
  on('process.run', ($, e) => {
    if (options.onRun) options.onRun(e)
    return { value: { exitCode: 0, stdout, stderr: '' } }
  })
}

test('a manual compaction returns the builder messages', async ($, on) => {
  stubBridge(on)
  const result = await $.session.compact({ trigger: 'manual', messages } as any)

  expect(result.messages?.length).toBe(1)
  expect(result.messages?.[0]?.role).toBe('user')
  expect(result.messages?.[0]?.text).toContain('[SESSION SNAPSHOT')
  expect(result.messages?.[0]?.text).toContain('SNAP_TEST_1')
  expect(result.messages?.[0]?.text).not.toContain('summary of the conversation')
})

test('the auto trigger uses the same bridge and builder path', async ($, on) => {
  let argv: readonly string[] = []
  stubBridge(on, { onRun: (e) => { argv = e.argv } })

  const result = await $.session.compact({ trigger: 'auto', messages } as any)

  expect(result.messages?.[0]?.text).toContain('[SESSION SNAPSHOT')
  expect(argv.length).toBe(2)
  expect(argv[0].endsWith('claude-session-snapshot-compact')).toBe(true)
  expect(argv[1]).toContain('/.memory-palace-runtime/data/claude-snapshots/.inbox/')
})

test('a builder skip is passed through without a summary', async ($, on) => {
  stubBridge(on, {
    stdout: JSON.stringify({ skip: 'session-snapshot-compact: no transcript messages' }),
  })
  const result = await $.session.compact({ trigger: 'manual', messages } as any)

  expect(result.skip).toContain('session-snapshot-compact')
  expect(result.messages).toBeUndefined()
})

test('a missing builder fails closed with skip', async ($, on) => {
  stubBridge(on, { exists: false })
  const result = await $.session.compact({ trigger: 'manual', messages } as any)

  expect(result.skip).toContain('builder missing')
  expect(result.messages).toBeUndefined()
})
