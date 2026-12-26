import test from 'node:test'
import assert from 'node:assert/strict'
import { syncFavorites } from '../src/lib/favorites.ts'

const base = 'https://api.github.com/repos/fdchen24/daily-ai-insight'
const file = base + '/contents/data/favorites.json'
const first = '2026-12-22T12:00:00.000Z'
const second = '2026-12-23T12:00:00.000Z'
const third = '2026-12-24T12:00:00.000Z'
const favorite = { id: 'a', favorite_at: first, snapshot: { title: '视觉 · 视频 🎥', type: 'frontier' } }
const removed = { id: 'a', favorite_at: null, favorite_removed_at: second }
const sync = (rows) => syncFavorites('test-only', rows, new AbortController().signal)
const content = (marks) => Buffer.from(JSON.stringify({
  app: 'daily-ai-insight', version: 1, marks,
})).toString('base64')
const response = (marks, sha = 'v1') => Response.json({
  type: 'file', encoding: 'base64', sha, content: content(marks),
})
const failed = (status) => new Response(null, { status })
const unpack = (put) => JSON.parse(Buffer.from(put.content, 'base64').toString())

function github(t, ...responses) {
  const puts = []
  t.mock.method(globalThis, 'fetch', async (url, init) => {
    assert.equal(init.headers.Authorization, 'Bearer test-only')
    assert.equal(init.cache, 'no-store')
    if (init.method === 'PUT') {
      assert.equal(url, file)
      const put = JSON.parse(init.body)
      assert.equal(put.branch, 'data')
      puts.push(put)
    } else {
      assert.equal(init.method, 'GET')
      assert.ok(url === file + '?ref=data' || url === base + '/git/blobs/v1')
    }
    assert.ok(responses.length, 'unexpected GitHub request')
    return responses.shift()
  })
  return puts
}

test('初次创建只上传收藏，不含令牌、阅读记录、链接和未同步过的删除', async (t) => {
  const puts = github(t, failed(404), Response.json({}, { status: 201 }))
  await sync([
    { ...favorite, read_at: second, progress: 0.7, secret: 'test-only',
      snapshot: { ...favorite.snapshot, links: { paper: 'test-only' } } },
    { id: 'b', read_at: first }, { ...removed, id: 'c' },
  ])
  assert.ok(!('sha' in puts[0]))
  assert.deepEqual(unpack(puts[0]).marks, [favorite])
  assert.ok(!JSON.stringify(unpack(puts[0])).includes('test-only'))
})

test('从另一设备拉取，重复同步不产生空提交', async (t) => {
  const puts = github(t, response([favorite]), response([favorite]))
  const rows = await sync([])
  assert.deepEqual(rows, [favorite])
  await sync(rows)
  assert.equal(puts.length, 0)
})

test('取消跨设备生效，旧备份不会恢复收藏，主动重新收藏可以恢复', async (t) => {
  const puts = github(t, response([favorite]), Response.json({}), response([removed]),
    response([removed]), Response.json({}))
  await sync([{ ...removed, snapshot: favorite.snapshot }])
  assert.deepEqual(unpack(puts[0]).marks, [removed])
  assert.deepEqual(await sync([favorite]), [removed])
  const again = { ...favorite, favorite_at: third }
  await sync([again])
  assert.deepEqual(unpack(puts[1]).marks, [again])
})

test('写入遇到冲突时按新 SHA 重试，保留两端的修改', async (t) => {
  const other = { ...favorite, id: 'b' }
  const puts = github(t, response([favorite]), failed(409),
    response([favorite, other], 'v2'), Response.json({}))
  await sync([removed])
  assert.deepEqual(puts.map((p) => p.sha), ['v1', 'v2'])
  assert.deepEqual(unpack(puts[1]).marks, [removed, other])
})

test('并发首次创建时不覆盖对方文件', async (t) => {
  const puts = github(t, failed(404), failed(422), response([favorite]))
  assert.deepEqual(await sync([]), [favorite])
  assert.equal(puts.length, 1)
})

test('超出 Contents 内联大小后按同一 SHA 读取', async (t) => {
  const puts = github(t, Response.json({ type: 'file', encoding: 'none', sha: 'v1' }),
    Response.json({ encoding: 'base64', content: content([favorite]) }))
  assert.deepEqual(await sync([]), [favorite])
  assert.equal(puts.length, 0)
})

test('损坏或未知格式、鉴权失败、服务不可用时不覆盖远端', async (t) => {
  const puts = github(t, failed(401), failed(403), failed(500), response([{}]),
    response([favorite, favorite]), Response.json({ type: 'file', encoding: 'base64',
      sha: 'v1', content: btoa('{"version":2}') }))
  for (let i = 0; i < 6; i++) await assert.rejects(sync([favorite]))
  assert.equal(puts.length, 0)
})

test('冲突重试有上限', async (t) => {
  const puts = github(t, ...Array.from({ length: 3 }, () => [response([]), failed(409)]).flat())
  await assert.rejects(sync([favorite]), /同时更新/)
  assert.equal(puts.length, 3)
})
