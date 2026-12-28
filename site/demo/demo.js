/* Three requests on the shared simulated desktop. ?lang=en or ?lang=pt picks the language. */
const PORTUGUESE = {
    'Aye, simulated on a GNOME desktop': 'Aye, simulado em um desktop GNOME',
    'Simulation of a GNOME desktop used by Aye': 'Simulação de um desktop GNOME usado pelo Aye',
    'Appearance': 'Aparência', 'Light': 'Claro', 'Dark': 'Escuro',
    'Report': 'Relatório', 'Quarterly report': 'Relatório trimestral', 'Sales by month': 'Vendas por mês',
    'Ready': 'Pronto', 'Listening': 'Ouvindo', 'Working': 'Trabalhando', 'Speaking': 'Falando',
    'Paused': 'Pausado', 'Needs approval': 'Aguarda aprovação',
    'I’m Aye, a voice agent for GNOME. Pick a request and watch.':
        'Sou o Aye, um agente de voz para GNOME. Escolha um pedido e veja.',
    'What should Aye do?': 'O que o Aye deve fazer?',
    'Move your mouse or tap the desktop to pause Aye.': 'Mexa o mouse ou toque no desktop para pausar o Aye.',
    'Take the mouse': 'Pegar o mouse',
    'Aye waits until you say continue.': 'O Aye espera até você mandar continuar.',
    'This can’t be undone, so Aye waits for your yes.': 'Isso não tem volta, então o Aye espera o seu sim.',
    'Simulation of automatic mode': 'Simulação do modo automático',
    'You have the mouse, so Aye paused.': 'O mouse é seu, então o Aye pausou.',
    'Continue': 'Continuar',
    'Approve action (high risk)': 'Aprovar ação (risco alto)',
    'May I delete the 2023 folder for good? Yes or no?': 'Posso apagar de vez a pasta 2023? Sim ou não?',
    'Allow for this task': 'Permitir nesta tarefa', 'Deny': 'Negar',
    'Permanently delete “2023”?': 'Apagar “2023” de vez?', 'Cancel': 'Cancelar', 'Delete': 'Apagar',

    'Turn on dark mode': 'Ligue o modo escuro',
    'Opened Appearance': 'Abriu Aparência', 'Clicked Dark': 'Clicou em Escuro',
    'Aye. Dark mode is on.': 'Aye. O modo escuro está ligado.',

    'Put these side by side and scroll the report': 'Ponha as janelas lado a lado e role o relatório',
    'Looked at the screen': 'Olhou a tela', 'Found 2 windows': 'Achou 2 janelas',
    'Moved both windows': 'Moveu as duas janelas', 'Scrolled': 'Rolou a página',
    'Aye. They are side by side, and the sales are on screen.': 'Aye. Estão lado a lado, e as vendas estão na tela.',

    'Delete my 2023 backups for good': 'Apague de vez meus backups de 2023',
    'Opened Backups': 'Abriu Backups', 'Clicked 2023': 'Clicou em 2023',
    'Pressed Shift+Delete': 'Apertou Shift+Delete', 'Clicked Delete': 'Clicou em Apagar',
    'Aye. The 2023 backups are gone.': 'Aye. Os backups de 2023 foram apagados.',
    'Okay, nothing was deleted.': 'Tudo bem, nada foi apagado.',
};
const wanted = new URLSearchParams(location.search).get('lang') ?? navigator.language;
if (wanted.toLowerCase().startsWith('pt')) {
    t = text => PORTUGUESE[text] ?? text;
    document.documentElement.lang = 'pt-BR';
    document.title = t(document.title);
    stage.setAttribute('aria-label', t(stage.getAttribute('aria-label')));
    const texts = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    while (texts.nextNode()) {
        const text = texts.currentNode.data;
        if (text.trim()) texts.currentNode.data = text.replace(text.trim(), t(text.trim()));
    }
}

/* Resolves with the visitor's answer. Nothing else moves the scene on. As in the real one, the
   frame stays, but moving the mouse is not a takeover, because the visitor needs it to answer. */
async function ask(id) {
    const chosen = document.activeElement;
    status.textContent = t('Needs approval');
    stage.classList.replace('working', 'asking');
    $('#approval').focus({preventScroll: true});  // The next Tab reaches the two answers.
    const yes = await new Promise(resolve => {
        for (const button of $$('[data-approve]')) button.onclick = () => resolve(!!button.dataset.approve);
    });
    if (id !== run) throw STOPPED;
    graceUntil = performance.now() + startGrace;
    stage.classList.replace('asking', 'working');
    chosen.focus({preventScroll: true});
    status.textContent = t('Working');
    return yes;
}

loop = false;
startGrace = 1500;  // The same time PointerWatch gives a user who has just clicked.
addRequests([
    SCENES.dark,
    {
        say: 'Put these side by side and scroll the report', hands: true,
        reply: 'Aye. They are side by side, and the sales are on screen.',
        async play(id) {
            step('Looked at the screen');
            await wait(900, id);
            await SCENES.side.play(id);
            await point($('#report'), id);
            stage.classList.add('scrolled');
            step('Scrolled');
            await wait(1200, id);
        },
    },
    {
        // In the file manager, because Aye refuses rm by default instead of asking.
        say: 'Delete my 2023 backups for good', hands: true,
        async play(id) {
            stage.classList.add('files');
            step('Opened Backups');
            await wait(900, id);
            await point($('#old i'), id);
            stage.classList.add('picked');
            step('Clicked 2023');
            await wait(700, id);
            if (!await ask(id)) return 'Okay, nothing was deleted.';
            stage.classList.add('sure');
            step('Pressed Shift+Delete');
            await wait(1000, id);
            await point($('#erase'), id);
            stage.classList.remove('sure');
            stage.classList.add('gone');
            step('Clicked Delete');
            await wait(900, id);
            return 'Aye. The 2023 backups are gone.';
        },
    },
]);
at = [55, 80];
cursor.style.transform = place(at);

/* Without a mouse, a button takes it. Keyboard focus follows the button that replaces it. */
$('#take').addEventListener('click', event => {
    pause(true);
    if (!event.detail) $('#hold button').focus();
});
$('#hold button').addEventListener('click', event => event.detail || $('#take').focus());

Promise.race([document.fonts.ready, new Promise(resolve => setTimeout(resolve, 1000))])
    .then(() => window.parent.postMessage({type: 'demo-ready'}, '*'));
