import { useState } from 'react'
import type { CharacterEntity, OwnPrivateLetter, SceneRecordAction } from '../api/client'
import { Icon } from './Icon'

type Note = { note_id: string; sender_name: string; text: string; sent_tick?: string | number }
type SceneAction = (text: string, action?: SceneRecordAction) => void

export function SceneLettersSection({ player, notes, letters, formatDate, canPrepareAction, onPrepareAction }: {
  player: CharacterEntity
  notes: Note[]
  letters: OwnPrivateLetter[]
  formatDate: (value: unknown) => string | undefined
  canPrepareAction: boolean
  onPrepareAction: SceneAction
}) {
  const [replyDrafts, setReplyDrafts] = useState<Record<string, string>>({})
  if (notes.length === 0 && letters.length === 0) return null
  return <>
    {notes.length > 0 && <section className="play-scene-section" aria-label="留给你的字条与捎信">
      <h3><Icon name="message" size={16} />留给你的字条与捎信</h3>
      <div className="play-scene-list">{notes.map((note) => {
        const sentDate = formatDate(note.sent_tick)
        return <article key={note.note_id} className="play-scene-macro-entry">
          <strong>{note.sender_name}</strong><span>{note.text}</span>{sentDate && <small>{sentDate}</small>}
        </article>
      })}</div>
    </section>}
    {letters.length > 0 && <section className="play-scene-section" aria-label="私人信件">
      <h3><Icon name="message" size={16} />私人信件</h3>
      <div className="play-scene-list">{letters.map((letter) => {
        const incoming = letter.recipient_id === player.id
        const letterDate = formatDate(letter.sent_tick)
        const replyText = replyDrafts[letter.letter_id] ?? ''
        return <article key={letter.letter_id} className="play-scene-macro-entry play-scene-letter">
          <strong>{incoming ? letter.sender_name : `寄给${letter.recipient_name}`}</strong>
          {letter.text && (!incoming || letter.delivery_status === 'delivered') && <span>{letter.text}</span>}
          {letterDate && <small>{letterDate}</small>}
          {incoming && letter.delivery_status === 'available_for_pickup' && letter.can_pickup && <button
            type="button" className="play-scene-observe" disabled={!canPrepareAction}
            onClick={() => onPrepareAction(`领取${letter.sender_name}留给我的信。`, { kind: 'async_letter', letter_id: letter.letter_id, operation: 'pickup' })}>领取来信</button>}
          {incoming && letter.delivery_status === 'delivered' && <small>{letter.read_tick != null ? '已阅读' : '待阅读'}</small>}
          {!incoming && letter.delivery_status === 'pending_delivery' && <small>
            {letter.pickup_place_name ? `等待对方到${letter.pickup_place_name}取信` : '等待对方到指定地点取信'}
          </small>}
          {!incoming && letter.delivery_status === 'delivered' && <small>已送达</small>}
          {incoming && letter.can_read && <button type="button" className="play-scene-observe" disabled={!canPrepareAction}
            onClick={() => onPrepareAction(`阅读${letter.sender_name}留给我的信并标记已读。`, { kind: 'async_letter', letter_id: letter.letter_id, operation: 'read' })}>
            阅读并标记已读<Icon name="arrow-right" size={15} />
          </button>}
          {!incoming && letter.reply_received && letter.reply_text && <div className="play-scene-letter-reply">
            <strong>{letter.recipient_name}的回信</strong><span>{letter.reply_text}</span>{letter.reply_delivered_tick && <small>已送达</small>}
          </div>}
          {incoming && letter.can_reply && <div className="play-scene-letter-reply-form">
            <label><span>写一段回信</span><textarea maxLength={320} value={replyText} disabled={!canPrepareAction}
              onChange={(event) => setReplyDrafts((current) => ({ ...current, [letter.letter_id]: event.target.value }))}
              aria-label={`给${letter.sender_name}写回信`} /></label>
            <button type="button" className="play-scene-observe" disabled={!canPrepareAction || !replyText.trim()}
              onClick={() => onPrepareAction(`给${letter.sender_name}回信。`, { kind: 'async_letter', letter_id: letter.letter_id, operation: 'reply', reply_text: replyText.trim() })}>
              预览回信<Icon name="arrow-right" size={15} />
            </button>
          </div>}
        </article>
      })}</div>
    </section>}
  </>
}
