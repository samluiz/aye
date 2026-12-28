document.documentElement.classList.add('js');
Object.assign(PORTUGUESE, {'Copy': 'Copiar', 'Copied': 'Copiado', 'Select it': 'Selecione'});

$('#clock').textContent = new Date().toLocaleString(document.documentElement.lang, {
    month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit', hour12: false,
});

for (const button of $$('.copy')) {
    button.addEventListener('click', async () => {
        const label = $('b', button);
        try {
            await navigator.clipboard.writeText($('code', button).textContent);
            label.textContent = t('Copied');
        } catch {
            button.classList.add('open');  // Shows the whole command, ready to select.
            label.textContent = t('Select it');
        }
        setTimeout(() => (label.textContent = t('Copy')), 2000);
    });
}

for (const button of $$('[data-answer]'))
    button.addEventListener('click', () => ($('#answer').textContent = button.dataset.answer));

/* The simulated desktop, from stage.js. Its clock only runs while it is on screen. */
visible = false;
new IntersectionObserver(([entry]) => (visible = entry.isIntersecting), {threshold: .25}).observe(stage);
addRequests([SCENES.dark, SCENES.side, SCENES.remind]);
perform(0);

/* The request, drawn as it scrolls into view. */
const lanes = $$('.lanes b');
for (const item of $$('#seq li')) {
    const from = +item.dataset.from, to = +item.dataset.to, span = Math.abs(from - to) + 1;
    const text = document.createElement('div');
    text.className = 'step';
    text.style.gridColumn = item.dataset.at;
    text.append(...item.childNodes);
    const link = $('a', text);
    link.href = `https://github.com/samluiz/aye/blob/main/${link.textContent}`;
    const arrow = document.createElement('div');
    arrow.className = to < from ? 'arrow back' : 'arrow';
    arrow.style.cssText = `grid-column:${Math.min(from, to)}/span ${span};--end:${50 / span}%`;
    item.append(arrow, text);

    new IntersectionObserver(([entry]) => {
        const passed = entry.boundingClientRect.top < innerHeight / 2;
        if (entry.isIntersecting || passed) item.classList.add('drawn');
        if (entry.isIntersecting)
            lanes.forEach((lane, i) => lane.classList.toggle('now', i + 1 === from || i + 1 === to));
    }, {rootMargin: '-25% 0px -35% 0px'}).observe(item);
}
