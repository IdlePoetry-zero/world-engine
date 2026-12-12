import type { KeyboardEvent, RefObject } from 'react'
import type { ActionDraft, Settings } from '../api/client'
import { Icon } from './Icon'
import { RuntimeProfileStatus } from './RuntimeProfileStatus'

export type ComposerMode = 'auto' | 'ask_gm' | 'roleplay' | 'action' | 'author'

const modes: ComposerMode[] = ['auto', 'ask_gm', 'roleplay', 'action', 'author']
const modeLabels: Record<ComposerMode, string> = { auto: '自动', ask_gm: '问 GM', roleplay: '角色说话', action: '行动', author: '作者指令' }
const modeHints: Record<ComposerMode, string> = {
  auto: '让 GM 判断是询问、对话还是行动。',
  ask_gm: '查询当前角色可知的信息，不推进世界时间。',
  roleplay: '以角色身份说话并进入世界交流。',
  action: '明确提交一项世界行动。',
  author: '作者权限下的设定编辑或干预。',
}

export function PlayComposer({
  mode, input, composer, sending, characterCanAct, composerReady, sceneDraftStale,
  showDraftStale, selectedRecipient, onClearRecipient,
  pendingActionDraft, failedRequest, conversationLoading, conversationError, playerDead,
  profile, profileLoading, profileError, onRetryProfile, onModeChange, onInputChange, onInputKey,
  onSend, onPrepare, onUpdateDraft, onConfirmDraft, onCancelDraft, onClearDraft,
}: {
  mode: ComposerMode
  input: string
  composer: RefObject<HTMLTextAreaElement | null>
  sending: boolean
  characterCanAct: boolean
  composerReady: boolean
  sceneDraftStale: boolean
  showDraftStale: boolean
  selectedRecipient: string | null
  onClearRecipient: () => void
  pendingActionDraft?: ActionDraft
  failedRequest: unknown
  conversationLoading: boolean
  conversationError: string | null
  playerDead: boolean
  profile: Pick<Settings, 'speed' | 'depth'> | null
  profileLoading: boolean
  profileError: string | null
  onRetryProfile: () => void
  onModeChange: (mode: ComposerMode) => void
  onInputChange: (input: string) => void
  onInputKey: (event: KeyboardEvent<HTMLTextAreaElement>) => void
  onSend: () => void
  onPrepare: () => void
  onUpdateDraft: (draft: ActionDraft) => void
  onConfirmDraft: (draft: ActionDraft) => void
  onCancelDraft: (draft: ActionDraft) => void
  onClearDraft: () => void
}) {
  const note = failedRequest
    ? '发送状态未确认；请先核对回执，再使用相同请求恢复。'
    : conversationLoading
      ? '正在从后端恢复会话。'
      : conversationError
        ? '对话状态不可用；重新读取前不会发送请求。'
        : playerDead
          ? '旧角色已去世：你仍可使用 GM 查询，行动与角色对话不可用。'
          : '查询与假设不会推进世界时间；行动结果以提交后的状态为准。'

  return <div className="composer-wrap">
    <div className="mode-switcher" role="group" aria-label="输入模式">
      {modes.map((value) => (
        <button type="button" key={value} className={'mode-option' + (mode === value ? ' selected' : '')}
          onClick={() => onModeChange(value)} title={!characterCanAct && value !== 'ask_gm' ? '当前角色只能向 GM 查询。' : modeHints[value]}
          aria-pressed={mode === value} disabled={!characterCanAct && value !== 'ask_gm'}>{modeLabels[value]}</button>
      ))}
    </div>
    {selectedRecipient && <div className="composer-recipient" role="status"><Icon name="user" size={13} /><span>这段对白将发送给 <strong>{selectedRecipient}</strong></span><button type="button" className="text-button" onClick={onClearRecipient} disabled={sending}>清除对象</button></div>}
    <div className="composer">
      <textarea ref={composer} value={input} onChange={(event) => onInputChange(event.target.value)} onKeyDown={onInputKey}
        aria-label="发送给 GM"
        placeholder={mode === 'ask_gm' ? '想向 GM 了解什么？' : mode === 'author' ? '输入作者指令…' : '描述你想说的话或采取的行动…'}
        rows={2} disabled={!composerReady} />
      <div className="composer-footer">
        <span><kbd>Enter</kbd> 发送 <span className="kbd-divider">·</span> <kbd>Shift + Enter</kbd> 换行</span>
        <button type="button" className="send-button" onClick={onSend} disabled={!input.trim() || !composerReady || sceneDraftStale} aria-label="发送消息">
          {sending ? <Icon name="spinner" size={17} /> : <Icon name="arrow-up" size={17} />}
        </button>
      </div>
    </div>
    {!pendingActionDraft && mode === 'action' && <button type="button" className="text-button"
      onClick={onPrepare} disabled={!composerReady || !input.trim() || sceneDraftStale}>先核对交易或邀约</button>}
    {pendingActionDraft && <div className="scene-draft-stale" aria-label="待确认行动">
      <span>{pendingActionDraft.review}</span>
      <button type="button" className="text-button" disabled={!composerReady || !characterCanAct || !input.trim() || sceneDraftStale} onClick={() => onUpdateDraft(pendingActionDraft)}>补充草稿</button>
      <button type="button" className="text-button" disabled={!composerReady || !characterCanAct || !pendingActionDraft.can_confirm || Boolean(input.trim())} onClick={() => onConfirmDraft(pendingActionDraft)}>确认执行</button>
      <button type="button" className="text-button" disabled={!composerReady} onClick={() => onCancelDraft(pendingActionDraft)}>取消草稿</button>
    </div>}
    {showDraftStale && <div className="scene-draft-stale" role="status">
      <span>原场景入口已失效。请清除草稿，再从当前场景选择。</span>
      <button type="button" className="text-button" onClick={onClearDraft}>清除草稿</button>
    </div>}
    <div className="composer-note"><Icon name="shield" size={12} /><span>{note}</span>
      <RuntimeProfileStatus profile={profile} loading={profileLoading} error={profileError} onRetry={onRetryProfile} />
    </div>
  </div>
}
