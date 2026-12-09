const search = document.getElementById('search');
const kind = document.getElementById('kind');
const events = [...document.querySelectorAll('.event')];
function filterEvents() {
  const query = search.value.trim().toLocaleLowerCase();
  let shown = 0;
  for (const event of events) {
    const matchesKind = kind.value === 'all' || event.dataset.kind === kind.value;
    const matchesText = !query || event.dataset.search.includes(query) || event.textContent.toLocaleLowerCase().includes(query);
    event.hidden = !(matchesKind && matchesText);
    if (!event.hidden) shown += 1;
  }
  document.getElementById('no-match').hidden = shown !== 0;
}
search.addEventListener('input', filterEvents);
kind.addEventListener('change', filterEvents);
