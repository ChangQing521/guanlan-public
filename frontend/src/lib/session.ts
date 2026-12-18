import type { Session } from '../api'

export function mergeSessionUpdate(previous: Session, next: Session): Session {
  if (!next.candles.length) return { ...next, candles: previous.candles }
  if (next.timeframe !== previous.timeframe) return next
  // The advance endpoint may return either a full visible window or a tiny
  // delta. Union by candle time so repeated advances never replace the
  // history with the last one-candle response.
  const candles = Array.from(new Map([...previous.candles, ...next.candles].map(candle => [Number(candle.time), candle])).values()).sort((left, right) => left.time - right.time)
  return candles.length >= previous.candles.length ? { ...next, candles } : next
}
