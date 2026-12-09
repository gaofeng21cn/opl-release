#!/usr/bin/env node
/**
 * Unified Release Note Generator for OPL products & companion apps.
 *
 * Collects deterministic Git tag-window commit evidence, filters release-bot
 * and housekeeping noise, invokes the shared `writer.mjs` LLM fallback chain
 * (`copilot-auto` -> OPL Gateway models -> deterministic mechanical grouping),
 * and emits both full GitHub Release notes and concise Sparkle appcast notes.
 */
import { execFileSync } from 'node:child_process'
import { mkdirSync, realpathSync, writeFileSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { pathToFileURL } from 'node:url'
import { parseArgs } from 'node:util'
import { writeWithReleaseNoteFallback } from './writer.mjs'

const SEMVER_CORE_RE = /^(\d+)\.(\d+)\.(\d+)$/

const NOISE_PATTERNS = [
  /^chore(?:\([^)]+\))?:\s*(?:prepare|bump|align|release)\b/i,
  /^release(?:\([^)]+\))?:\s*(?:(?:prepare|bump|cut)\s+)?v?\d+\.\d+\.\d+/i,
  /^Sync\s+.+\s+Cask\s+from\s+release$/i,
  /^chore\(channels\):\s*(?:promote|stage|weekly promote)\b/i,
  /^Merge\s+branch\s+/i,
]

const HOUSEKEEPING_PATTERNS = [
  /^chore\((?:deps|deps-dev|ci)\):/i,
  /^build\((?:deps|deps-dev)\):/i,
  /^ci(?:\([^)]+\))?:/i,
]

export function parseSemverTag(tag, { prefix = 'v', suffix = '' } = {}) {
  if (typeof tag !== 'string') return null
  if (!tag.startsWith(prefix) || (suffix && !tag.endsWith(suffix))) return null
  const core = tag.slice(prefix.length, suffix ? tag.length - suffix.length : undefined)
  // Exclude prerelease or rolling channel tags (e.g. macos-stable, v1.0.0-nightly)
  const match = SEMVER_CORE_RE.exec(core)
  if (!match) return null
  return {
    tag,
    version: core,
    tuple: [Number(match[1]), Number(match[2]), Number(match[3])],
  }
}

export function compareTuples(a, b) {
  for (let i = 0; i < 3; i += 1) {
    if (a[i] !== b[i]) return a[i] - b[i]
  }
  return 0
}

export function inferTagAffixes(currentTag) {
  const m = /^([a-zA-Z-]*?)(\d+\.\d+\.\d+)(-[a-zA-Z0-9._-]+)?$/.exec(currentTag)
  if (!m) return { prefix: 'v', version: currentTag.replace(/^v/, ''), suffix: '' }
  return { prefix: m[1] || '', version: m[2], suffix: m[3] || '' }
}

function gitLines(repoDir, args) {
  try {
    const out = execFileSync('git', ['-C', repoDir, ...args], {
      encoding: 'utf8',
      stdio: ['ignore', 'pipe', 'ignore'],
    })
    return out.split(/\r?\n/).map((s) => s.trim()).filter(Boolean)
  } catch {
    return []
  }
}

const PRERELEASE_STAGE_RANK = {
  alpha: 1,
  beta: 2,
  pre: 3,
  rc: 4,
}

export function parseOrderedReleaseTag(tag, { prefix = 'v' } = {}) {
  if (typeof tag !== 'string' || !tag.startsWith(prefix)) return null
  const rest = tag.slice(prefix.length)
  const m = /^(\d+)\.(\d+)\.(\d+)(?:-([a-zA-Z]+)(?:[._-]?(\d+))?)?$/.exec(rest)
  if (!m) return null
  const stage = m[4] ? m[4].toLowerCase() : ''
  if (stage && !(stage in PRERELEASE_STAGE_RANK)) return null
  return {
    tag,
    isPrerelease: Boolean(stage),
    orderTuple: [
      Number(m[1]),
      Number(m[2]),
      Number(m[3]),
      stage ? 0 : 1,
      stage ? PRERELEASE_STAGE_RANK[stage] : 0,
      m[5] ? Number(m[5]) : 0,
    ],
  }
}

export function compareOrderTuples(a, b) {
  const len = Math.max(a.length, b.length)
  for (let i = 0; i < len; i += 1) {
    const av = a[i] ?? 0
    const bv = b[i] ?? 0
    if (av !== bv) return av - bv
  }
  return 0
}

export function resolvePreviousReleaseTag(repoDir, currentTag, explicitPrevious = '') {
  if (explicitPrevious && explicitPrevious !== currentTag) return explicitPrevious
  const { prefix, suffix } = inferTagAffixes(currentTag)
  const rawTags = gitLines(repoDir, ['tag', '-l'])

  const currentParsed = parseSemverTag(currentTag, { prefix, suffix })
  if (currentParsed && !suffix) {
    const stableCandidates = rawTags
      .map((t) => parseSemverTag(t, { prefix, suffix: '' }))
      .filter((item) => item && compareTuples(item.tuple, currentParsed.tuple) < 0)
      .sort((a, b) => compareTuples(b.tuple, a.tuple))
    if (stableCandidates.length > 0) return stableCandidates[0].tag
  }

  const orderedCurrent = parseOrderedReleaseTag(currentTag, { prefix })
  if (orderedCurrent) {
    const orderedCandidates = rawTags
      .map((t) => parseOrderedReleaseTag(t, { prefix }))
      .filter((item) => item && compareOrderTuples(item.orderTuple, orderedCurrent.orderTuple) < 0)
      .sort((a, b) => compareOrderTuples(b.orderTuple, a.orderTuple))
    if (orderedCandidates.length > 0) return orderedCandidates[0].tag
  }

  if (!currentParsed) return ''
  const fallbackCandidates = rawTags
    .map((t) => parseSemverTag(t, { prefix, suffix }))
    .filter((item) => item && compareTuples(item.tuple, currentParsed.tuple) < 0)
    .sort((a, b) => compareTuples(b.tuple, a.tuple))

  return fallbackCandidates[0]?.tag ?? ''
}

export function isNoiseCommit(subject) {
  const trimmed = String(subject ?? '').trim()
  if (!trimmed) return true
  return NOISE_PATTERNS.some((re) => re.test(trimmed))
}

export function isHousekeepingCommit(subject) {
  const trimmed = String(subject ?? '').trim()
  return HOUSEKEEPING_PATTERNS.some((re) => re.test(trimmed))
}

export function classifyCommitSubject(rawSubject) {
  const subject = String(rawSubject ?? '').trim()
  const conventional = /^([a-zA-Z]+)(?:\(([^)]+)\))?!?:\s*(.+)$/.exec(subject)
  if (!conventional) {
    return { kind: 'feature', scope: '', text: subject, raw: subject }
  }
  const type = conventional[1].toLowerCase()
  const scope = conventional[2]?.trim() || ''
  const body = conventional[3].trim()
  const formatted = body.charAt(0).toUpperCase() + body.slice(1)
  if (['feat', 'perf', 'ui', 'ux', 'style'].includes(type)) {
    return { kind: 'feature', scope, text: formatted, raw: subject }
  }
  if (['fix', 'bugfix', 'hotfix', 'security'].includes(type)) {
    return { kind: 'fix', scope, text: formatted, raw: subject }
  }
  if (['refactor', 'docs'].includes(type)) {
    return { kind: 'improvement', scope, text: formatted, raw: subject }
  }
  return { kind: 'maintenance', scope, text: formatted, raw: subject }
}

export function collectCommitWindow(repoDir, { previousTag = '', currentRef = 'HEAD', maxInitial = 15 } = {}) {
  const rangeArgs = previousTag
    ? ['log', '--no-merges', '--format=%H%x09%s', `${previousTag}..${currentRef}`]
    : ['log', '--no-merges', `-n`, String(maxInitial), '--format=%H%x09%s', currentRef]
  const rawLines = gitLines(repoDir, rangeArgs)
  const seen = new Set()
  const meaningful = []
  const housekeeping = []
  let filteredNoiseCount = 0

  for (const line of rawLines) {
    const tabIdx = line.indexOf('\t')
    const subject = (tabIdx >= 0 ? line.slice(tabIdx + 1) : line).trim()
    if (!subject) continue
    if (isNoiseCommit(subject)) {
      filteredNoiseCount += 1
      continue
    }
    const dedupeKey = subject.toLowerCase().replace(/\s+/g, ' ')
    if (seen.has(dedupeKey)) continue
    seen.add(dedupeKey)
    if (isHousekeepingCommit(subject)) {
      housekeeping.push(classifyCommitSubject(subject))
    } else {
      meaningful.push(classifyCommitSubject(subject))
    }
  }

  return {
    totalCommits: rawLines.length,
    filteredNoiseCount,
    meaningful,
    housekeeping,
  }
}

export function buildMechanicalHighlights(windowData) {
  const items = windowData.meaningful.length > 0
    ? windowData.meaningful
    : windowData.housekeeping.slice(0, 5)

  if (items.length === 0) {
    return [
      '## 更新亮点',
      '',
      '- 例行版本维护、构建签名校验与发布渠道同步更新。',
    ].join('\n')
  }

  const features = items.filter((i) => i.kind === 'feature' || i.kind === 'improvement')
  const fixes = items.filter((i) => i.kind === 'fix')
  const maint = items.filter((i) => i.kind === 'maintenance')

  const renderItem = (item) => (item.scope ? `- **${item.scope}**：${item.text}` : `- ${item.text}`)

  const sections = ['## 更新亮点', '']
  if (features.length > 0 && fixes.length > 0) {
    sections.push('### 功能与体验优化', ...features.slice(0, 8).map(renderItem), '')
    sections.push('### 问题修复', ...fixes.slice(0, 8).map(renderItem))
    if (maint.length > 0 && features.length + fixes.length < 4) {
      sections.push('', '### 工程与维护', ...maint.slice(0, 4).map(renderItem))
    }
  } else {
    for (const item of [...features, ...fixes, ...maint].slice(0, 10)) {
      sections.push(renderItem(item))
    }
  }
  return sections.join('\n').trimEnd()
}

export function buildLlmPrompt({ productName, version, previousTag, meaningful, housekeeping }) {
  const commitLines = (meaningful.length > 0 ? meaningful : housekeeping)
    .slice(0, 20)
    .map((c, idx) => `${idx + 1}. ${c.raw}`)
    .join('\n')

  return [
    `你是 One Person Lab 产品发布说明编辑。请根据下方真实 Git 提交记录，为 **${productName} ${version}**（上一版本：${previousTag || '首个版本'}）撰写简洁、专业、面向终端用户的中文“更新亮点”章节。`,
    '',
    '严格输出规范：',
    '1. 只输出 `## 更新亮点` 标题及其下方的 2～6 条无序列表（`- **模块或主题**：具体改进价值`），不要输出标题头、安装命令或对比链接（这些由外部模板自动拼接）。',
    '2. 必须 100% 基于给定的提交事实提炼用户可感知的功能改进、交互体验优化或稳定性修复，严禁编造未出现的特性。',
    '3. 把底层工程缩写转化为自然清晰的中文表达；严禁出现 40 位 Git SHA、CI 内部变量名、`chore: prepare` 或空括号 `()`。',
    '',
    '本版本真实提交记录：',
    commitLines,
  ].join('\n')
}

export function validateLlmHighlights(rawContent) {
  let cleaned = String(rawContent ?? '').trim()
  const fenced = /^```(?:markdown|md)?\s*\n([\s\S]*?)\n```$/i.exec(cleaned)
  if (fenced) cleaned = fenced[1].trim()

  if (!cleaned.startsWith('## 更新亮点')) {
    const idx = cleaned.indexOf('## 更新亮点')
    if (idx >= 0) cleaned = cleaned.slice(idx).trim()
    else if (/^[-*]\s+/m.test(cleaned)) cleaned = `## 更新亮点\n\n${cleaned}`
    else throw new Error('missing_highlights_heading')
  }

  if (!/[\u4e00-\u9fff]/.test(cleaned)) throw new Error('missing_chinese_copy')
  if (!/^-\s+\S+/m.test(cleaned)) throw new Error('missing_bullet_items')
  if (/\b[0-9a-f]{40}\b/i.test(cleaned)) throw new Error('leaked_raw_commit_sha')
  if (/chore:\s*prepare|opl-package-publisher|\(\s*\)/i.test(cleaned)) {
    throw new Error('forbidden_noise_or_empty_parens')
  }
  // Keep only the highlights section if the model appended extra ## sections
  const lines = cleaned.split(/\r?\n/)
  const kept = [lines[0]]
  for (let i = 1; i < lines.length; i += 1) {
    if (/^##\s+/.test(lines[i]) && !/^###\s+/.test(lines[i])) break
    kept.push(lines[i])
  }
  const result = kept.join('\n').trimEnd()
  if (result.length < 24 || result.length > 3200) throw new Error('invalid_highlights_length')
  return result
}

export function renderDistributionFooter({
  profile = 'generic',
  productName,
  version,
  tag,
  repository,
  brewCask = '',
  dmgName = '',
}) {
  const lines = ['## 安装与升级', '']
  switch (profile) {
    case 'macos-sparkle': {
      const asset = dmgName || `${productName.replace(/\s+/g, '-')}.dmg`
      lines.push(
        `- **应用内无感升级（推荐已安装用户）**：在菜单栏打开 **${productName}** 点击“检查更新”，通过 Ed25519 签名的 Sparkle 2 通道直接完成升级。`,
      )
      if (brewCask) {
        lines.push(`- **Homebrew Cask 安装**：\`brew install --cask gaofeng21cn/one-person-lab/${brewCask}\``)
      }
      lines.push(
        `- **手动安装包下载**：下载经 Apple Developer ID 签名与公证的通用安装包 \`${asset}\`（附 \`${asset}.sha256\` 校验文件）。`,
      )
      break
    }
    case 'macos-windows-sparkle': {
      const asset = dmgName || 'OPL-Fleet-Agent.dmg'
      lines.push(
        `- **macOS（通用架构）**：支持菜单栏 Sparkle 2 应用内自动更新、Homebrew 安装（\`brew install --cask gaofeng21cn/one-person-lab/${brewCask || 'opl-fleet-agent'}\`）或直接下载签名公证包 \`${asset}\`。`,
        `- **Windows（x64）**：支持 WinSparkle 应用内自动更新（\`windows-appcast.xml\`），首次安装请下载 \`OPL-Fleet-Agent-Windows-win-x64-Setup.exe\` 或免安装压缩包 \`OPL-Fleet-Agent-Windows-win-x64.zip\`。`,
      )
      break
    }
    case 'openwrt-feed': {
      lines.push(
        `- **OpenWrt 路由器固件端（${tag}）**：本 Release 提供通过 ARM64 QEMU 双轨净室验收的 OpenWrt 25.12（\`apk\`）与 24.10（\`opkg\`）签名薄壳安装包及纯源码 Release Bundle。`,
        `- **macOS 桌面控制端（Apple Silicon \`arm64\`）**：首次安装请运行 \`brew tap gaofeng21cn/one-person-lab && brew install --cask opl-netfleet\`，或下载经虚拟机验收后发布的固定通道安装包 [\`OPL-NetFleet-macos-arm64.dmg\`](https://github.com/${repository}/releases/download/macos-stable/OPL-NetFleet-macos-arm64.dmg)（校验文件：[\`OPL-NetFleet-macos-arm64.dmg.sha256\`](https://github.com/${repository}/releases/download/macos-stable/OPL-NetFleet-macos-arm64.dmg.sha256)），装后支持 Sparkle 应用内自动升级。`,
      )
      break
    }
    case 'cockpit-docker-kiosk': {
      lines.push(
        `- **家庭/节点网关容器（多架构 \`linux/amd64\` + \`linux/arm64\`）**：拉取 \`ghcr.io/${repository}:${version}\`（镜像摘要清单见附件 \`OPL-Fleet-Cockpit-Gateway-Docker-${version}.txt\`）。`,
        `- **Android 伴侣屏客户端**：容器已内嵌最新签名安装包，也可直接从本页下载 \`Ambient-Ops-Kiosk-${version}.apk\` 并对照 \`SHA256SUMS\` 校验签名摘要。`,
      )
      break
    }
    case 'cloud-bundle': {
      lines.push(
        `- **云端多架构镜像**：\`ghcr.io/${repository}:${version}\`（已通过 Clean-Host 本地运行时验收与构建溯源签名）。`,
        `- **Linux 独立部署包**：提供 \`opl-cloud-linux-amd64.tar.gz\` 与 \`opl-cloud-linux-arm64.tar.gz\`，安装或升级前请先核对 \`SHA256SUMS\`。`,
      )
      break
    }
    case 'android-apk': {
      const asset = dmgName || 'app-base-release.apk'
      if (repository.endsWith('/opl-link')) {
        lines.push(
          `- **Android 应用内无感升级（推荐已安装用户）**：旧版独立仓（\`v0.4.0-beta.*\`）与统一仓用户均可直接在 **${productName}** 设置页点击“检查更新”完成平滑热升级，自动继承已有登录态并清理旧版缓存。`,
          `- **Android 安装包下载**：请从下方 Assets（或 \`dl.medopl.com\` 高速镜像通道）下载签名安装包 \`${asset}\`，安装前可对照 \`SHA256SUMS.txt\` 核验 SHA-256 摘要。`,
          `- **Cloud Web 与 iOS / iPadOS**：网页端直接访问 [\`https://link.medopl.com\`](https://link.medopl.com) 即可使用同构工作台；iOS / iPadOS 端通过 TestFlight / App Store 分发通道同步更新。`,
        )
      } else {
        lines.push(
          `- **Android 安装包下载**：请从下方 Assets 下载签名安装包 \`${asset}\`，并在安装或升级前对照 \`SHA256SUMS.txt\` 核验 SHA-256 摘要。`,
        )
      }
      break
    }
    default: {
      lines.push(`- 请从下方 Assets 下载对应平台发行产物，并在部署前核对 SHA-256 校验值。`)
      break
    }
  }
  return lines.join('\n')
}

export async function generateProductReleaseNotes({
  repoDir = process.cwd(),
  repository = process.env.GITHUB_REPOSITORY || 'gaofeng21cn/opl-release',
  tag,
  productName,
  previousTag = '',
  currentRef = 'HEAD',
  distributionProfile = 'generic',
  brewCask = '',
  dmgName = '',
  writerOptions = {},
} = {}) {
  if (!tag) throw new Error('Missing required --tag')
  const { version } = inferTagAffixes(tag)
  const displayProduct = productName || repository.split('/')[1] || tag
  const resolvedPrevTag = resolvePreviousReleaseTag(repoDir, tag, previousTag)
  const windowData = collectCommitWindow(repoDir, {
    previousTag: resolvedPrevTag,
    currentRef,
  })

  let highlights
  let writerMeta
  if (windowData.meaningful.length === 0) {
    highlights = buildMechanicalHighlights(windowData)
    writerMeta = {
      mode: 'mechanical',
      reason: 'no_user_facing_commits_in_window',
      attempts: [],
    }
  } else {
    const prompt = buildLlmPrompt({
      productName: displayProduct,
      version,
      previousTag: resolvedPrevTag,
      meaningful: windowData.meaningful,
      housekeeping: windowData.housekeeping,
    })
    const res = await writeWithReleaseNoteFallback(
      prompt,
      (raw) => validateLlmHighlights(raw),
      () => buildMechanicalHighlights(windowData),
      writerOptions,
    )
    highlights = res.value
    writerMeta = res.writer
  }

  const distSection = renderDistributionFooter({
    profile: distributionProfile,
    productName: displayProduct,
    version,
    tag,
    repository,
    brewCask,
    dmgName,
  })

  const compareLine = resolvedPrevTag
    ? `**完整变更记录**：[\`${resolvedPrevTag}...${tag}\`](https://github.com/${repository}/compare/${resolvedPrevTag}...${tag})`
    : `**发布版本标签**：[\`${tag}\`](https://github.com/${repository}/releases/tag/${tag})`

  const fullMarkdown = `${highlights}\n\n${distSection}\n\n${compareLine}\n`
  const sparkleMarkdown = `${highlights}\n`

  return {
    markdown: fullMarkdown,
    sparkleMarkdown,
    receipt: {
      schema: 'opl.product-release-notes-receipt.v1',
      repository,
      product_name: displayProduct,
      tag,
      version,
      previous_tag: resolvedPrevTag || null,
      commit_window: {
        total_commits: windowData.totalCommits,
        meaningful_commits: windowData.meaningful.length,
        housekeeping_commits: windowData.housekeeping.length,
        filtered_noise_commits: windowData.filteredNoiseCount,
      },
      writer: writerMeta,
    },
  }
}

async function main() {
  const { values } = parseArgs({
    options: {
      'repo-dir': { type: 'string', default: '.' },
      repo: { type: 'string', default: process.env.GITHUB_REPOSITORY || '' },
      tag: { type: 'string' },
      'product-name': { type: 'string', default: '' },
      'previous-tag': { type: 'string', default: '' },
      'current-ref': { type: 'string', default: 'HEAD' },
      'distribution-profile': { type: 'string', default: 'generic' },
      'brew-cask': { type: 'string', default: '' },
      'dmg-name': { type: 'string', default: '' },
      output: { type: 'string', default: '' },
      'sparkle-output': { type: 'string', default: '' },
      'receipt-output': { type: 'string', default: '' },
    },
    strict: true,
  })

  if (!values.tag) {
    throw new Error('Usage: generate-product-notes.mjs --tag <vX.Y.Z> [--product-name <Name>] [--distribution-profile <profile>] [--output <file>]')
  }

  const result = await generateProductReleaseNotes({
    repoDir: resolve(values['repo-dir']),
    repository: values.repo || process.env.GITHUB_REPOSITORY || 'gaofeng21cn/opl-release',
    tag: values.tag,
    productName: values['product-name'],
    previousTag: values['previous-tag'],
    currentRef: values['current-ref'],
    distributionProfile: values['distribution-profile'],
    brewCask: values['brew-cask'],
    dmgName: values['dmg-name'],
  })

  if (values.output) {
    const outPath = resolve(values.output)
    mkdirSync(dirname(outPath), { recursive: true })
    writeFileSync(outPath, result.markdown, 'utf8')
  } else {
    process.stdout.write(result.markdown)
  }

  if (values['sparkle-output']) {
    const spPath = resolve(values['sparkle-output'])
    mkdirSync(dirname(spPath), { recursive: true })
    writeFileSync(spPath, result.sparkleMarkdown, 'utf8')
  }

  if (values['receipt-output']) {
    const rcPath = resolve(values['receipt-output'])
    mkdirSync(dirname(rcPath), { recursive: true })
    writeFileSync(rcPath, JSON.stringify(result.receipt, null, 2) + '\n', 'utf8')
  }

  process.stderr.write(
    `[release-note-writer] tag=${result.receipt.tag} prev=${result.receipt.previous_tag || 'none'} mode=${result.receipt.writer.mode} model=${result.receipt.writer.model || 'none'} commits=${result.receipt.commit_window.meaningful_commits}/${result.receipt.commit_window.total_commits}\n`,
  )
}

function isDirectCliEntry(metaUrl, argvPath) {
  if (!argvPath) return false
  try {
    return metaUrl === pathToFileURL(realpathSync(argvPath)).href
  } catch {
    return metaUrl === pathToFileURL(resolve(argvPath)).href
  }
}

if (isDirectCliEntry(import.meta.url, process.argv[1])) {
  main().catch((err) => {
    console.error(err instanceof Error ? err.message : String(err))
    process.exit(1)
  })
}
