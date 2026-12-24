import { useCallback, useEffect, useRef, useState } from 'react'
import run from '../sample/run.json'
import type { Turn } from './useChatStream'

export const SAMPLE = run

/** Plays the prepared answers word by word. No server and no AI is involved. */
export function useSampleRun() {
  const [turns, setTurns] = useState<Turn[]>([])
  const timer = useRef<ReturnType<typeof setInterval>>()
  useEffect(() => () => clearInterval(timer.current), [])

  const ask = useCallback((index: number) => {
    clearInterval(timer.current)
    const { question, answer, sources } = run.turns[index]
    const words = answer.match(/\S+\s*/g) ?? []
    const id = Date.now()
    let shown = 0
    setTurns((prev) => [
      // An answer that was still playing is completed at once.
      ...prev.map((t) => (t.status === 'done' ? t : finished(t))),
      { id, question, answer: '', sources: [], status: 'streaming' },
    ])
    timer.current = setInterval(() => {
      shown += 1
      const done = shown >= words.length
      if (done) clearInterval(timer.current)
      setTurns((prev) =>
        prev.map((t) =>
          t.id !== id
            ? t
            : done
              ? { ...t, answer, sources, status: 'done' }
              : { ...t, answer: words.slice(0, shown).join('') },
        ),
      )
    }, 45)
  }, [])

  return { turns, ask }
}

function finished(turn: Turn): Turn {
  const { answer, sources } = run.turns.find((t) => t.question === turn.question)!
  return { ...turn, answer, sources, status: 'done' }
}
