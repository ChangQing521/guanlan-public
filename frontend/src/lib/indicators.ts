import type { Candle } from '../api'
import type { IndicatorConfig } from '../types/ui'

/** Same output as the previous O(n·period) window-sum SMA, computed in O(n). */
function smaData(candles: Candle[], period: number) {
  const result: { time: Candle['time']; value: number }[] = []
  if (period <= 0 || candles.length < period) return result
  let sum = 0
  for (let index = 0; index < candles.length; index++) {
    sum += candles[index].close
    if (index >= period) sum -= candles[index - period].close
    if (index + 1 >= period) result.push({ time: candles[index].time, value: sum / period })
  }
  return result
}

function emaData(candles: Candle[], period: number) {
  const factor = 2 / (period + 1)
  let ema = 0
  return candles.flatMap((candle, index) => {
    ema = index === 0 ? candle.close : (candle.close - ema) * factor + ema
    return index + 1 < period ? [] : [{ time: candle.time, value: ema }]
  })
}

export function indicatorData(candles: Candle[], indicator: IndicatorConfig) {
  if (indicator.kind === 'SMA') return smaData(candles, indicator.period)
  return emaData(candles, indicator.period)
}
