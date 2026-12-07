import assert from 'node:assert/strict'
import { execFileSync } from 'node:child_process'
import { mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import test from 'node:test'
import {
  buildMechanicalHighlights,
  collectCommitWindow,
  generateProductReleaseNotes,
  isNoiseCommit,
  resolvePreviousReleaseTag,
  validateLlmHighlights,
} from '../scripts/release-note-writer/generate-product-notes.mjs'

function initTempGitRepo() {
  const dir = mkdtempSync(join(tmpdir(), 'opl-notes-test-'))
  const git = (...args) => execFileSync('git', ['-C', dir, ...args], { stdio: 'ignore' })
  git('init', '-b', 'main')
  git('config', 'user.name', 'Test User')
  git('config', 'user.email', 'test@example.com')

  writeFileSync(join(dir, 'file.txt'), 'v1\n')
  git('add', 'file.txt')
  git('commit', '-m', 'feat(core): initial release baseline')
  git('tag', 'v0.1.0')
  git('tag', 'macos-stable')

  writeFileSync(join(dir, 'file.txt'), 'v2\n')
  git('add', 'file.txt')
  git('commit', '-m', 'feat(bridge): 支持多机算力实时吞吐率展示 (#12)')

  writeFileSync(join(dir, 'file.txt'), 'v3\n')
  git('add', 'file.txt')
  git('commit', '-m', 'fix(sse): 修复断网重连后心跳计时器泄漏问题 (#13)')

  writeFileSync(join(dir, 'file.txt'), 'v4\n')
  git('add', 'file.txt')
  git('commit', '-m', 'chore: prepare opl-fleet-cockpit 0.1.1')
  git('tag', 'v0.1.1')
  return dir
}

test('resolves previous SemVer tag while ignoring rolling macos-stable tags', () => {
  const dir = initTempGitRepo()
  try {
    assert.equal(resolvePreviousReleaseTag(dir, 'v0.1.1'), 'v0.1.0')
  } finally {
    rmSync(dir, { recursive: true, force: true })
  }
})

test('filters release-bot preparation noise and builds structured mechanical fallback', async () => {
  const dir = initTempGitRepo()
  try {
    assert.equal(isNoiseCommit('chore: prepare opl-fleet-cockpit 0.1.60'), true)
    assert.equal(isNoiseCommit('release: prepare v0.9.76'), true)
    assert.equal(isNoiseCommit('Sync opl-fleet-agent Cask from release'), true)
    assert.equal(isNoiseCommit('fix(sse): clean up heartbeat timers'), false)

    const windowData = collectCommitWindow(dir, { previousTag: 'v0.1.0', currentRef: 'v0.1.1' })
    assert.equal(windowData.meaningful.length, 2)
    assert.equal(windowData.filteredNoiseCount, 1)

    const mech = buildMechanicalHighlights(windowData)
    assert.match(mech, /## 更新亮点/)
    assert.match(mech, /### 功能与体验优化/)
    assert.match(mech, /### 问题修复/)
    assert.doesNotMatch(mech, /chore: prepare/)

    const generated = await generateProductReleaseNotes({
      repoDir: dir,
      repository: 'gaofeng21cn/opl-fleet-cockpit',
      tag: 'v0.1.1',
      currentRef: 'v0.1.1',
      productName: 'OPL Fleet Cockpit',
      distributionProfile: 'cockpit-docker-kiosk',
      writerOptions: { copilotToken: '', apiKey: '' },
    })
    assert.equal(generated.receipt.writer.mode, 'mechanical')
    assert.equal(generated.receipt.previous_tag, 'v0.1.0')
    assert.match(generated.markdown, /ghcr\.io\/gaofeng21cn\/opl-fleet-cockpit:0\.1\.1/)
    assert.match(generated.markdown, /compare\/v0\.1\.0\.\.\.v0\.1\.1/)
    assert.doesNotMatch(generated.sparkleMarkdown, /安装与升级/)
  } finally {
    rmSync(dir, { recursive: true, force: true })
  }
})

test('validates online LLM output and rejects raw SHAs or empty parens', () => {
  const valid = validateLlmHighlights(
    '```markdown\n## 更新亮点\n\n- **状态栏桥接**：新增多机算力实时吞吐率展示。\n- **连接稳定性**：修复断线重连后计时器未释放的问题。\n```',
  )
  assert.match(valid, /^## 更新亮点/)
  assert.throws(
    () => validateLlmHighlights('## 更新亮点\n\n- macOS Apple Silicon () builds'),
    /forbidden_noise_or_empty_parens/,
  )
  assert.throws(
    () => validateLlmHighlights('## 更新亮点\n\n- Source 33396f14ff6ad71735c4c8b2d67da88910efa4e0'),
    /leaked_raw_commit_sha/,
  )
})
