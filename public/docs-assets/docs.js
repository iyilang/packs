document.querySelector('[data-nav-select]')?.addEventListener('change', event => {
  window.location.href = event.currentTarget.value;
});

document.querySelector('[data-docs-filter]')?.addEventListener('input', event => {
  const query = event.currentTarget.value.trim().toLowerCase();
  [...document.querySelectorAll('.docs-nav-tree .docs-nav-item')].reverse().forEach(item => {
    const label = item.querySelector(':scope > .docs-nav-row > .docs-nav-link');
    const children = item.querySelector(':scope > .docs-nav-sublist');
    const childMatches = children && [...children.children].some(child => !child.hidden);
    item.hidden = query !== '' && !label.textContent.toLowerCase().includes(query) && !childMatches;
    if (query && childMatches) {
      children.hidden = false;
      item.querySelector(':scope > .docs-nav-row > [data-nav-toggle]').setAttribute('aria-expanded', 'true');
    }
  });
});

document.querySelectorAll('[data-nav-toggle]').forEach(button => {
  button.addEventListener('click', () => {
    const list = document.getElementById(button.getAttribute('aria-controls'));
    list.hidden = !list.hidden;
    button.setAttribute('aria-expanded', String(!list.hidden));
  });
});

document.querySelectorAll('[data-copy]').forEach(button => {
  button.addEventListener('click', async () => {
    await navigator.clipboard.writeText(button.previousElementSibling.textContent);
    button.textContent = 'Copied';
  });
});

// A build page asks for its status until the answer is final. The page the
// server drew is already right; this keeps it right, ticks the running step's
// time between answers, and reloads into the docs once they are published.
const build = document.querySelector('[data-build]');
if (build) {
  const PATIENT_AFTER = 10 * 60 * 1000;
  const opened = Date.now();
  const note = build.querySelector('[data-build-note]');
  const following = note.textContent;
  const steps = new Map([...build.querySelectorAll('[data-step]')].map(item => [item.dataset.step, item]));
  let began = 0;
  let next;

  const write = (element, text) => {
    if (element.textContent !== text) element.textContent = text;
  };
  const clock = seconds => {
    const pad = value => String(value).padStart(2, '0');
    const hours = Math.floor(seconds / 3600);
    const minutes = Math.floor(seconds / 60) % 60;
    return hours > 0 ? `${hours}:${pad(minutes)}:${pad(seconds % 60)}` : `${minutes}:${pad(seconds % 60)}`;
  };
  const tick = () => {
    const time = build.querySelector('[data-state="current"] [data-step-time][data-seconds]');
    if (time) write(time, clock(Math.max(0, Math.floor((Date.now() - began) / 1000))));
  };
  // Answers count whole seconds, so the clock only moves to one that disagrees
  // with it by more than that; otherwise it would stutter on every answer.
  const start = seconds => {
    const at = Date.now() - seconds * 1000;
    if (Math.abs(at - began) > 1500) began = at;
  };
  const draw = answer => {
    build.dataset.stage = answer.stage;
    write(build.querySelector('[data-build-title]'), answer.title);
    write(build.querySelector('[data-build-detail]'), answer.detail);
    write(build.querySelector('[data-build-tag]'), answer.tag);
    write(note, following);
    note.hidden = answer.ready;
    document.title = `${answer.module.split('/').pop()}: ${answer.title} | iyi docs`;
    answer.steps.forEach(step => {
      const item = steps.get(step.id);
      const time = item.querySelector('[data-step-time]');
      if (step.state === 'current' && item.dataset.state !== 'current') began = 0;
      item.dataset.state = step.state;
      write(item.querySelector('[data-step-state]'), step.state);
      if (step.seconds === null) {
        // The published answer has no times; the ones already shown stand.
        delete time.dataset.seconds;
        if (step.state !== 'done') write(time, '');
      } else {
        time.dataset.seconds = step.seconds;
        if (step.state === 'current') start(step.seconds);
        else write(time, clock(step.seconds));
      }
    });
    tick();
  };
  const wait = seconds => {
    clearTimeout(next);
    next = setTimeout(ask, seconds * 1000 * (Date.now() - opened > PATIENT_AFTER ? 5 : 1));
  };
  const ask = async () => {
    clearTimeout(next);
    let answer;
    try {
      const response = await fetch(build.dataset.build, { cache: 'no-store', signal: AbortSignal.timeout(15000) });
      answer = await response.json();
    } catch {
      write(note, 'The build status could not be read. Trying again.');
      wait(5);
      return;
    }
    // One missed answer from the build service does not undo the steps shown.
    if (answer.stage === 'unavailable' && build.dataset.stage !== 'unavailable') {
      write(note, answer.detail);
      wait(answer.poll);
      return;
    }
    draw(answer);
    if (answer.poll > 0) wait(answer.poll);
    else setTimeout(() => window.location.reload(), answer.ready ? 900 : 0);
  };

  note.hidden = false;
  const running = build.querySelector('[data-state="current"] [data-seconds]');
  if (running) start(Number(running.dataset.seconds));
  setInterval(tick, 250);
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden) ask();
  });
  wait(Number(build.dataset.poll));
}
