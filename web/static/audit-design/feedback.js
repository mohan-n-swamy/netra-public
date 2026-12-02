(() => {
  'use strict';
  async function send(url, body) {
    const response = await fetch(url, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
    const result = await response.json();
    if (!response.ok) throw new Error(typeof result.detail === 'string' ? result.detail : 'Could not save. Please check the fields and try again.');
    return result;
  }
  const panel = document.getElementById('reviewFeedback');
  if (panel) {
    const endpoint = `${panel.dataset.root}/api/review/${panel.dataset.item}`;
    const status = document.getElementById('feedbackStatus');
    const select = document.getElementById('groomingIssues');
    let commentRequest = null;
    async function refresh() {
      const response = await fetch(`${endpoint}/feedback`, {cache: 'no-store'});
      if (!response.ok) throw new Error('Unable to load saved feedback. Your review answers are unaffected.');
      const data = await response.json();
      const saved = new Set(data.observations.map(row => row.issue_code));
      select.replaceChildren();
      for (const row of data.issues) {
        const option = document.createElement('option');
        option.value = row.code; option.textContent = row.label;
        option.disabled = saved.has(row.code); select.append(option);
      }
      for (const [id, rows, label] of [
        ['savedIssues', data.observations, row => row.issue_label],
        ['savedComments', data.comments, row => `${row.body} · ${new Date(row.created_at).toLocaleString()}`]
      ]) {
        const list = document.getElementById(id); list.replaceChildren();
        for (const row of rows) { const item = document.createElement('li'); item.textContent = label(row); list.append(item); }
      }
    }
    document.getElementById('saveIssues').addEventListener('click', async event => {
      const codes = Array.from(select.selectedOptions).filter(option => !option.disabled).map(option => option.value);
      if (!codes.length) { status.textContent = 'Choose at least one new grooming observation.'; return; }
      event.target.disabled = true;
      try { await send(`${endpoint}/observations`, {codes}); await refresh(); status.textContent = 'Observations saved. Audit verdicts unchanged.'; }
      catch (error) { status.textContent = error.message; }
      finally { event.target.disabled = false; }
    });
    document.getElementById('saveComment').addEventListener('click', async event => {
      const field = document.getElementById('reviewComment'); const body = field.value.trim();
      if (!body) { status.textContent = 'Enter a comment before saving.'; return; }
      if (!commentRequest || commentRequest.body !== body) commentRequest = {body, request_id: crypto.randomUUID()};
      event.target.disabled = true;
      try { await send(`${endpoint}/comments`, commentRequest); field.value = ''; commentRequest = null; await refresh(); status.textContent = 'Comment saved. Audit verdicts unchanged.'; }
      catch (error) { status.textContent = error.message; }
      finally { event.target.disabled = false; }
    });
    refresh().catch(error => { status.textContent = error.message; });
  }
  const admin = document.getElementById('issueAdmin');
  if (admin) {
    const status = document.getElementById('issueAdminStatus');
    document.getElementById('addIssue').addEventListener('submit', async event => {
      event.preventDefault(); const data = new FormData(event.target);
      try { await send(`${admin.dataset.root}/api/grooming-issues`, {code: data.get('code'), label: data.get('label')}); location.reload(); }
      catch (error) { status.textContent = error.message; }
    });
    admin.querySelectorAll('.issue-state').forEach(button => button.addEventListener('click', async () => {
      try { await send(`${admin.dataset.root}/api/grooming-issues/${encodeURIComponent(button.dataset.code)}/state`, {active: button.dataset.active === 'true'}); location.reload(); }
      catch (error) { status.textContent = error.message; }
    }));
  }
})();
