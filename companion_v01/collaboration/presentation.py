"""Model-facing projection of events already filtered to the viewer's room epoch."""


def model_room_event(event: dict) -> dict:
    kind = event['kind']
    data = event.get('data') or {}
    if kind == 'message':
        out = {'seq': event['seq'], 'sender': event['sender_label'], 'body': event['body']}
        if event.get('reply_to_seq'):
            out['reply_to'] = event.get('reply_preview') or {'seq': event['reply_to_seq']}
    else:
        # No chat-message sequence on system notices: they cannot be quoted.
        out = {'kind': kind, 'by': event['sender_label']}
        if event.get('body'):
            out['note'] = event['body']
        for key in ('display_name', 'announcement', 'order', 'title'):
            if data.get(key):
                out[key] = data[key]
    for key, label in (('mention_labels', 'mentions'), ('target_labels', 'called'), ('artifacts', 'artifacts')):
        if event.get(key):
            out[label] = event[key]
    return out
