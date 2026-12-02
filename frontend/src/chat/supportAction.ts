import type { ChatReply } from '../api/types'

export function isSupportAction(action: ChatReply['actions'][number]) {
  return action.type === 'contact_specialist' ||
    (action.type === 'open_request_form' && action.payload.kind === 'support')
}

export function preferredSupportAction(actions: ChatReply['actions']) {
  const support = actions.filter(isSupportAction)
  return support.find(action => 'comment_draft' in action.payload && action.payload.comment_draft) ?? support[0]
}
