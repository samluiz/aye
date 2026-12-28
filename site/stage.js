const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];

/* The simulated desktop, shared by the landing page and /demo/. Its clock only runs while it is
   visible and not paused. A classic script on purpose: the demo is opened in a sandboxed frame
   without an origin, where browsers refuse to load modules. */
const stage = $('#stage'), cursor = $('#cursor'), status = $('#status');
const calm = matchMedia('(prefers-reduced-motion: reduce)').matches;
let paused = false, visible = true, run = 0, motion = null, at = null, graceUntil = 0;
let scenes = [], loop = true;
let startGrace = 0;    // How long to ignore the mouse after Aye starts to work.

/* The simulation follows the language of the page. Pages add their own texts. */
const PORTUGUESE = {
    'Ready': 'Pronto', 'Listening': 'Ouvindo', 'Working': 'Trabalhando', 'Speaking': 'Falando',
    'Paused': 'Em pausa',
    'Turn on dark mode': 'Ligue o modo escuro',
    'Opened Appearance': 'Abriu Aparência', 'Clicked Dark': 'Clicou em Escuro',
    'Aye. Dark mode is on.': 'Aye. O modo escuro está ligado.',
    'Put these windows side by side': 'Ponha as janelas lado a lado',
    'Found 2 windows': 'Achou 2 janelas', 'Moved both windows': 'Moveu as duas janelas',
    'Aye. They are side by side.': 'Aye. Estão lado a lado.',
    'Remind me to call Ana at five': 'Me lembre de ligar para a Ana às cinco',
    'Set a reminder for 17:00': 'Criou um lembrete para as 17:00',
    'Aye. I’ll remind you at five.': 'Aye. Eu lembro você às cinco.',
};
const t = text => document.documentElement.lang === 'pt-BR' ? PORTUGUESE[text] ?? text : text;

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
    cursor.style.transform = place(at);
    motion.cancel();
    motion = null;
}
function step(text) {
    const line = document.createElement('div');
    line.textContent = t(text);
    $('#steps').append(line);
}

const SCENES = {
    dark: {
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
    side: {
        say: 'Put these windows side by side', reply: 'Aye. They are side by side.', hands: true,
        async play(id) {
            step('Found 2 windows');
            await wait(1100, id);
            stage.classList.add('side');
            step('Moved both windows');
            await wait(1300, id);
        },
    },
    remind: {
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
};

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
        for (;; index = (index + 1) % scenes.length) {
            const scene = scenes[index];
            reset();
            $$('#tabs button').forEach((b, i) => b.setAttribute('aria-pressed', i === index));
            status.textContent = t('Listening');
            await wait(600, id);
            for (const word of t(scene.say).split(' ')) {
                $('#you').textContent += `${word} `;
                await wait(170, id);
            }
            await wait(300, id);
            status.textContent = t('Working');
            graceUntil = performance.now() + startGrace;
            stage.classList.toggle('working', !!scene.hands);
            await wait(500, id);
            const reply = await scene.play(id) ?? scene.reply;
            stage.classList.remove('working');
            status.textContent = t('Speaking');
            $('#reply').textContent = t(reply);
            await wait(2600, id);
            await scene.after?.(id);
            if (!loop) break;
        }
        status.textContent = t('Ready');
    } catch (error) {
        if (error !== STOPPED) throw error;
    }
}

function pause(certain = false) {
    if (paused || !stage.classList.contains('working')) return;
    if (!certain && performance.now() < graceUntil) return;
    paused = true;
    stage.classList.add('paused');
    if (motion?.playState === 'running') motion.pause();
    status.textContent = t('Paused');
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
    status.textContent = t('Working');
});

function addRequests(list) {
    scenes = list;
    scenes.forEach((scene, index) => {
        const button = document.createElement('button');
        button.type = 'button';
        button.textContent = t(scene.say);
        button.addEventListener('click', () => perform(index));
        $('#tabs .fine').before(button);
    });
}
addEventListener('resize', () => motion || !at || (cursor.style.transform = place(at)));
