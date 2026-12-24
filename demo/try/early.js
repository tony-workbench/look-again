// Runs before the page is drawn: a reload in the middle of an order must not show the first screen for a moment.
try {
  const kept = JSON.parse(localStorage.getItem('lookagain.try.v1'));
  if (kept?.lines?.length && kept.stage) {
    document.querySelector('#main').setAttribute('data-stage', kept.stage);
    // the browser keeps the page before this one on the screen until try.js has the bike ready (try.css: .waiting)
    if (kept.sample) document.documentElement.classList.add('waiting');
  }
} catch {
  // nothing saved, or storage is turned off: the first screen is right
}
