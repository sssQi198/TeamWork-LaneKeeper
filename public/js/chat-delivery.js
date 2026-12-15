/** A manual-retry outbox. A transport error is not proof that the server did not save. */
export function createChatDelivery({ session, sendMessage, onMessages = () => {}, onChange = () => {},
  timeoutMs = 30000, setTimer = setTimeout, clearTimer = clearTimeout }) {
  const active = new Map();
  let generation = 0;
  const keyFor = (uid, gid, id) => JSON.stringify([uid, gid, id]);

  function send(uid, gid, item, context) {
    const key = keyFor(uid, gid, item.clientMessageId);
    if (active.has(key)) return active.get(key).promise;
    const epoch = generation;
    const controller = new AbortController();
    const request = { controller, promise: null };
    active.set(key, request);
    session.patch(uid, gid, item.clientMessageId, { status: 'sending', error: '' });
    onChange(uid, gid);
    request.promise = (async () => {
      const timeout = setTimer(() => controller.abort(), timeoutMs);
      try {
        const response = await sendMessage(gid, item.text, item.clientMessageId, controller.signal);
        if (epoch !== generation) return;
        if (!response?.message?.id) throw new Error('服务器未确认消息保存，请重试核对');
        const current = session.get(uid, gid).outbox.find(entry => entry.clientMessageId === item.clientMessageId);
        const agentStatus = current?.agentStatus === 'completed' ? 'completed'
          : response.agentStatus || (response.reply ? 'completed' : item.agentStatus === 'not_requested' ? 'not_requested' : 'unknown');
        session.patch(uid, gid, item.clientMessageId, {
          status: 'sent', serverMessageId: response.message.id, serverMessage: response.message,
          agentStatus, agentError: agentStatus === 'completed' ? '' : response.agentError?.message || '', error: ''
        });
        onMessages(uid, gid, [response.message, response.reply].filter(Boolean), context);
      } catch (error) {
        if (epoch !== generation) return;
        const current = session.get(uid, gid).outbox.find(entry => entry.clientMessageId === item.clientMessageId);
        // A successful GET acknowledgement outranks a lost POST response.
        if (current?.status === 'sent') {
          session.patch(uid, gid, item.clientMessageId, { agentStatus: current.agentStatus === 'pending' ? 'unknown' : current.agentStatus });
        } else {
          const explanation = error.code === 'storage_error' ? '服务器保存失败，消息尚未发送，请稍后重试。'
            : error.name === 'AbortError' ? '发送超时，结果尚未确认。可手动重试核对，不会重复保存。'
            : error.status ? error.message : '网络异常，发送结果尚未确认。可手动重试核对，不会重复保存。';
          session.patch(uid, gid, item.clientMessageId, { status: 'failed', error: explanation,
            retryable: ![400, 403, 404, 409].includes(error.status) });
        }
      } finally {
        clearTimer(timeout);
        if (active.get(key) === request) active.delete(key);
        if (epoch === generation) onChange(uid, gid);
      }
    })();
    return request.promise;
  }

  return {
    send,
    reset() {
      generation++;
      for (const request of active.values()) request.controller.abort();
      active.clear();
    }
  };
}
