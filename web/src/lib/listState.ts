/** 按浏览历史条目保留列表状态。重新从底栏进入同一路径时使用新的默认值。 */
import { useLayoutEffect, useRef, useState } from 'react'
import { useLocation } from 'react-router-dom'

const lists = new Map<string, Map<string, unknown>>()

function remember(key: string, field: string, value: unknown) {
  let state = lists.get(key)
  if (!state) {
    state = new Map()
    lists.set(key, state)
    const oldest = lists.keys().next().value
    if (lists.size > 50 && oldest !== undefined) lists.delete(oldest)
  }
  state.set(field, value)
}

export function useListState<T>(field: string, initial: T) {
  const { key } = useLocation()
  const [value, setValue] = useState<T>(() => (lists.get(key)?.get(field) as T | undefined) ?? initial)
  useLayoutEffect(() => remember(key, field, value), [key, field, value])
  return [value, setValue] as const
}

/** 等异步列表挂载后再恢复位置。切换筛选条件引起的重新加载不应重复回滚。 */
export function useListPosition(ready: boolean) {
  const { key } = useLocation()
  const restored = useRef(false)
  useLayoutEffect(() => {
    if (!ready) return
    const y = lists.get(key)?.get('scrollY')
    if (!restored.current && typeof y === 'number') window.scrollTo(0, y)
    restored.current = true
    const save = () => remember(key, 'scrollY', window.scrollY)
    window.addEventListener('scroll', save, { passive: true })
    return () => window.removeEventListener('scroll', save)
  }, [key, ready])
}
