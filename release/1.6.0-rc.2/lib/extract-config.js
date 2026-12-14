/**
 * 2026-12-10 · 设置页「提炼引擎」的配置读写与连通性测试。
 *
 * 为什么用行编辑而不是 YAML 解析再 dump：config.yaml 里有大量注释，
 * 整体 dump 会把它们全丢掉；这里只动目标行，其余一个字节不动。
 */
import fs from 'node:fs'

function backup (configPath) {
  const stamp = new Date().toISOString().replace(/[-:]/g, '').replace('T', '-').slice(0, 15)
  for (let i = 0; i < 100; i++) {
    const target = configPath + '.bak-extract-' + stamp + (i ? '-' + i : '')
    try { fs.copyFileSync(configPath, target, fs.constants.COPYFILE_EXCL); return target }
    catch (e) { if (e && e.code === 'EEXIST') continue; throw e }
  }
  throw new Error('备份文件名连续冲突')
}

/** 读 features.cloud_extract + llm.large 的 base_url/model/api_key（key 只回尾号）。 */
export function readExtractConfig (configPath, opts) {
  const withSecret = Boolean(opts && opts.withSecret)
  const out = { mode: 'local', baseUrl: '', model: '', keySet: false, keyTail: '', key: '', keyPlaceholder: false }
  let text = ''
  try { text = fs.readFileSync(configPath, 'utf8') } catch { return out }
  const lines = text.split(/\r?\n/)
  let inFeatures = false
  for (const line of lines) {
    if (/^features\s*:/.test(line)) { inFeatures = true; continue }
    if (inFeatures && /^\S/.test(line)) inFeatures = false
    if (!inFeatures) continue
    const m = line.match(/^\s+cloud_extract\s*:\s*([^#]*)/)
    if (m && String(m[1]).trim().toLowerCase() === 'true') out.mode = 'cloud'
  }
  let inLlm = false
  let inLarge = false
  for (const line of lines) {
    if (/^llm\s*:/.test(line)) { inLlm = true; inLarge = false; continue }
    if (inLlm && /^\S/.test(line)) inLlm = false
    if (!inLlm) continue
    if (/^  large\s*:/.test(line)) { inLarge = true; continue }
    if (inLarge && /^  \S/.test(line)) inLarge = false
    if (!inLarge) continue
    const m = line.match(/^\s+(api_key|base_url|model)\s*:\s*(.*)$/)
    if (!m) continue
    const val = String(m[2] || '').replace(/\s+#.*$/, '').trim().replace(/^['\"]|['\"]$/g, '')
    if (m[1] === 'api_key') {
      const placeholder = /ROTATE_ME/.test(val) || val.indexOf('sk-xxx') === 0
      out.keySet = Boolean(val) && !placeholder
      out.keyPlaceholder = placeholder
      out.keyTail = val ? val.slice(-4) : ''
      if (withSecret) out.key = placeholder ? '' : val
    }
    if (m[1] === 'base_url') out.baseUrl = val
    if (m[1] === 'model') out.model = val
  }
  return out
}

/** 只改 llm.large 下的 api_key / base_url / model（保留注释与顺序）。 */
export function writeExtractConfig (configPath, patch) {
  const raw = fs.readFileSync(configPath, 'utf8')
  const eol = raw.indexOf('\r\n') >= 0 ? '\r\n' : '\n'
  const lines = raw.split(/\r?\n/)
  let llmIdx = -1
  for (let i = 0; i < lines.length; i++) {
    if (/^llm\s*:\s*(#.*)?$/.test(lines[i])) { llmIdx = i; break }
  }
  if (llmIdx < 0) throw new Error('config.yaml 里找不到 llm: 段')
  let largeIdx = -1
  for (let i = llmIdx + 1; i < lines.length; i++) {
    if (/^\S/.test(lines[i])) break
    if (/^  large\s*:\s*(#.*)?$/.test(lines[i])) { largeIdx = i; break }
  }
  if (largeIdx < 0) throw new Error('llm: 下找不到 large: 段')
  const changed = []
  for (const key of Object.keys(patch)) {
    const value = patch[key]
    if (value == null) continue
    let hit = -1
    for (let i = largeIdx + 1; i < lines.length; i++) {
      if (/^\S/.test(lines[i]) || /^  \S/.test(lines[i])) break
      if (new RegExp('^\\s+' + key + '\\s*:').test(lines[i])) { hit = i; break }
    }
    if (hit >= 0) {
      const comment = (lines[hit].match(/\s+#.*$/) || [''])[0]
      lines[hit] = '    ' + key + ': ' + value + comment
    } else {
      lines.splice(largeIdx + 1, 0, '    ' + key + ': ' + value)
      largeIdx += 1
    }
    changed.push(key)
  }
  const backupPath = backup(configPath)
  if (changed.length) {
    const tmp = configPath + '.tmp-extract-' + process.pid + '-' + Date.now()
    try {
      fs.writeFileSync(tmp, lines.join(eol), 'utf8')
      fs.renameSync(tmp, configPath)
    } catch (error) {
      try { fs.unlinkSync(tmp) } catch (e) { /* ignore */ }
      throw error
    }
  }
  return { changed: changed, backupPath: backupPath }
}

/** 真调一次云端：8 秒超时，返回延迟与状态码（不打印 key）。 */
export async function testExtractEndpoint (opts) {
  const url = String(opts.baseUrl || '').replace(/\/+$/, '') + '/chat/completions'
  const t0 = Date.now()
  const ctrl = new AbortController()
  const timer = setTimeout(function () { ctrl.abort() }, opts.timeoutMs || 8000)
  try {
    const resp = await fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', Authorization: 'Bearer ' + opts.apiKey },
      body: JSON.stringify({
        model: opts.model,
        messages: [{ role: 'user', content: '只回复 ok' }],
        max_tokens: 8,
        temperature: 0
      }),
      signal: ctrl.signal
    })
    const text = await resp.text()
    return { ok: resp.ok, status: resp.status, ms: Date.now() - t0, sample: text.slice(0, 240) }
  } catch (error) {
    const isAbort = error && error.name === 'AbortError'
    return { ok: false, ms: Date.now() - t0, error: isAbort ? '超时' : String(error) }
  } finally {
    clearTimeout(timer)
  }
}