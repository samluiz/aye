const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];
document.documentElement.classList.add('js');

$('#clock').textContent = new Date().toLocaleString('en', {
    month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit', hour12: false,
});

for (const button of $$('.copy')) {
    button.addEventListener('click', async () => {
        const label = $('b', button);
        try {
            await navigator.clipboard.writeText($('code', button).textContent);
            label.textContent = 'Copied';
        } catch {
            button.classList.add('open');  // Shows the whole command, ready to select.
            label.textContent = 'Select it';
        }
        setTimeout(() => (label.textContent = 'Copy'), 2000);
    });
}

for (const button of $$('[data-answer]'))
    button.addEventListener('click', () => ($('#answer').textContent = button.dataset.answer));

/* The simulated desktop. Its clock only runs while it is visible and not paused. */
const stage = $('#stage'), cursor = $('#cursor'), status = $('#status');
const calm = matchMedia('(prefers-reduced-motion: reduce)').matches;
let paused = false, visible = false, run = 0, motion = null, at = null, graceUntil = 0;

const STOPPED = Symbol('stopped');
async function wait(ms, id) {
    let last = performance.now();
    while (ms > 0) {
        await new Promise(requestAnimationFrame);
        const now = performance.now();
        if (!paused && visible) ms -= Math.min(now - last, 100);
        last = now;
        if (id !== run) throw STOPPED;
    }
}

// Positions are percentages of the stage, so they survive a resize.
const place = ([x, y]) => `translate(${x * stage.clientWidth / 100}px, ${y * stage.clientHeight / 100}px)`;
function centerOf(element) {
    const s = stage.getBoundingClientRect(), r = element.getBoundingClientRect();
    return [(r.x + r.width / 2 - s.x) / s.width * 100, (r.y + r.height / 2 - s.y) / s.height * 100];
}
async function point(element, id) {
    const target = centerOf(element);
    motion = cursor.animate([{transform: place(at)}, {transform: place(target)}],
        {duration: calm ? 1 : 1300, easing: 'cubic-bezier(.5,0,.2,1)', fill: 'forwards'});
    await wait(1350, id);
    at = target;
}
function step(text) {
    const line = document.createElement('div');
    line.textContent = text;
    $('#steps').append(line);
}

const SCENES = [
    {
        say: 'Turn on dark mode', reply: 'Aye. Dark mode is on.', hands: true,
        async play(id) {
            stage.classList.add('front');
            step('Opened Appearance');
            await wait(900, id);
            await point($('#dark'), id);
            $('#dark').classList.add('sel');
            $('#light').classList.remove('sel');
            stage.classList.add('dark');
            step('Clicked Dark');
            await wait(900, id);
        },
    },
    {
        say: 'Put these windows side by side', reply: 'Aye. They are side by side.', hands: true,
        async play(id) {
            step('Found 2 windows');
            await wait(1100, id);
            stage.classList.add('side');
            step('Moved both windows');
            await wait(1300, id);
        },
    },
    {
        say: 'Remind me to call Ana at five', reply: 'Aye. I’ll remind you at five.',
        async play(id) {
            step('Set a reminder for 17:00');
            await wait(900, id);
        },
        async after(id) {
            status.textContent = '17:00';
            stage.classList.add('alert');
            await wait(2800, id);
        },
    },
];

function reset() {
    stage.className = '';
    paused = false;
    motion?.cancel();
    motion = null;
    at = innerWidth <= 760 ? [55, 76] : [55, 80];
    cursor.style.transform = place(at);
    for (const id of ['#steps', '#reply', '#you']) $(id).textContent = '';
    $('#light').classList.add('sel');
    $('#dark').classList.remove('sel');
}

async function perform(index) {
    const id = ++run;
    try {
        for (;; index = (index + 1) % SCENES.length) {
            const scene = SCENES[index];
            reset();
            $$('#tabs button').forEach((b, i) => b.setAttribute('aria-pressed', i === index));
            status.textContent = 'Listening';
            await wait(600, id);
            for (const word of scene.say.split(' ')) {
                $('#you').textContent += `${word} `;
                await wait(170, id);
            }
            await wait(300, id);
            status.textContent = 'Working';
            stage.classList.toggle('working', !!scene.hands);
            await wait(500, id);
            await scene.play(id);
            stage.classList.remove('working');
            status.textContent = 'Speaking';
            $('#reply').textContent = scene.reply;
            await wait(2600, id);
            await scene.after?.(id);
        }
    } catch (error) {
        if (error !== STOPPED) throw error;
    }
}

function pause() {
    if (paused || !stage.classList.contains('working') || performance.now() < graceUntil) return;
    paused = true;
    stage.classList.add('paused');
    if (motion?.playState === 'running') motion.pause();
    status.textContent = 'Paused';
}
let rest = null;
stage.addEventListener('pointermove', event => {
    if (event.pointerType !== 'mouse') return;
    rest ??= [event.clientX, event.clientY];
    if (Math.hypot(event.clientX - rest[0], event.clientY - rest[1]) < 14) return;
    rest = [event.clientX, event.clientY];
    pause();
});
stage.addEventListener('click', event => event.target.closest('#hold') || pause());
$('#hold button').addEventListener('click', () => {
    graceUntil = performance.now() + 2500;  // Time to move the mouse away.
    paused = false;
    stage.classList.remove('paused');
    if (motion?.playState === 'paused') motion.play();
    status.textContent = 'Working';
});

SCENES.forEach((scene, index) => {
    const button = document.createElement('button');
    button.type = 'button';
    button.textContent = scene.say;
    button.addEventListener('click', () => perform(index));
    $('#tabs .fine').before(button);
});
new IntersectionObserver(([entry]) => (visible = entry.isIntersecting), {threshold: .25}).observe(stage);
addEventListener('resize', () => motion || !at || (cursor.style.transform = place(at)));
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
