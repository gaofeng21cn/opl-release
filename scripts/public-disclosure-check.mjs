#!/usr/bin/env node
/**
 * Reusable zero-disclosure static scanner for public OPL repositories.
 *
 * Scans tracked/working text files for personal local filesystem paths,
 * credential-shaped tokens, and optional caller-supplied forbidden tokens
 * (via --forbid-token or OPL_FORBIDDEN_PUBLIC_TOKENS comma-separated env).
 */
import fs from 'node:fs';
import path from 'node:path';

const SKIP_DIRS = new Set([
  '.git',
  'node_modules',
  '.venv',
  'venv',
  'dist',
  'build',
  '.next',
  '.astro',
  '.wrangler',
  '__pycache__',
  '.pytest_cache',
  '.worktrees',
]);

const ALLOWED_HOME_USERS = new Set([
  'runner',
  'alice',
  'bob',
  'user',
  'username',
  'example',
  'developer',
  'operator',
  'admin',
  'ubuntu',
  'debian',
  'root',
]);

const HOME_PATH_RE = /\/(?:Users|home)\/([A-Za-z0-9._-]+)\//g;
const CREDENTIAL_PATTERNS = [
  { id: 'github_classic_token', re: /\bgh[pousr]_[A-Za-z0-9]{30,}\b/ },
  { id: 'github_fine_grained_pat', re: /\bgithub_pat_[A-Za-z0-9_]{40,}\b/ },
  { id: 'aws_access_key', re: /\bAKIA[0-9A-Z]{16}\b/ },
  { id: 'private_key_pem', re: /-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----/ },
];

function parseArgs(argv) {
  let root = process.cwd();
  const forbidTokens = [];
  for (let i = 2; i < argv.length; i += 1) {
    const arg = argv[i];
    if (arg === '--root' && argv[i + 1]) {
      root = path.resolve(argv[i + 1]);
      i += 1;
    } else if (arg === '--forbid-token' && argv[i + 1]) {
      forbidTokens.push(argv[i + 1]);
      i += 1;
    }
  }
  const envTokens = (process.env.OPL_FORBIDDEN_PUBLIC_TOKENS || '')
    .split(',')
    .map((s) => s.trim())
    .filter(Boolean);
  return { root, forbidTokens: [...new Set([...forbidTokens, ...envTokens])] };
}

function scanTree(root, forbidTokens) {
  const findings = [];
  const selfRel = path.normalize('scripts/public-disclosure-check.mjs');

  function walk(dir) {
    for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
      if (SKIP_DIRS.has(entry.name)) continue;
      const full = path.join(dir, entry.name);
      const rel = path.relative(root, full);
      if (entry.isSymbolicLink()) continue;
      if (entry.isDirectory()) {
        walk(full);
        continue;
      }
      if (path.normalize(rel) === selfRel) continue;
      let buf;
      try {
        const st = fs.statSync(full);
        if (st.size > 2 * 1024 * 1024) continue;
        buf = fs.readFileSync(full);
      } catch {
        continue;
      }
      if (buf.includes(0)) continue;
      const text = buf.toString('utf8');

      HOME_PATH_RE.lastIndex = 0;
      let match;
      while ((match = HOME_PATH_RE.exec(text)) !== null) {
        const account = match[1];
        if (!ALLOWED_HOME_USERS.has(account.toLowerCase())) {
          findings.push({ file: rel, rule: 'personal_home_path', detail: match[0] });
          break;
        }
      }

      for (const pat of CREDENTIAL_PATTERNS) {
        if (pat.re.test(text)) {
          findings.push({ file: rel, rule: pat.id, detail: 'credential-shaped literal' });
        }
      }

      for (const token of forbidTokens) {
        if (token && text.includes(token)) {
          findings.push({ file: rel, rule: 'forbidden_token', detail: token });
        }
      }
    }
  }

  walk(root);
  return findings;
}

const { root, forbidTokens } = parseArgs(process.argv);
const findings = scanTree(root, forbidTokens);
if (findings.length > 0) {
  process.stderr.write(JSON.stringify({ ok: false, root, findings }, null, 2) + '\n');
  process.exitCode = 1;
} else {
  process.stdout.write(JSON.stringify({ ok: true, root, findings: 0 }) + '\n');
}
