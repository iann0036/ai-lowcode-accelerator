function overrideLoginLink() {
  const scriptTag = document.getElementById('oauth-login-script');
  const loginLink = document.querySelector('a[href="/signup"]');

  if (loginLink) {
    const newLoginLink = loginLink.cloneNode(true);
    loginLink.parentNode.replaceChild(newLoginLink, loginLink);

    newLoginLink.setAttribute('href', scriptTag.dataset.startFlowUri);
    newLoginLink.port = scriptTag.dataset.startFlowPort;
    newLoginLink.querySelector('button').innerHTML = scriptTag.dataset.buttonLabel;

    newLoginLink.addEventListener('click', (event) => {
      setTimeout(() => { newLoginLink.removeAttribute('href') }, 100);
      const button = newLoginLink.querySelector('button');
      button.disabled = true;
      button.innerHTML = `
        <svg width="38" height="38" viewBox="0 0 38 38" stroke="#000">
          <g fill="none" fill-rule="evenodd">
            <g transform="translate(1 1)" stroke-width="2">
              <circle stroke-opacity="0.5" cx="18" cy="18" r="18" />
              <path d="M36 18c0-9.94-8.06-18-18-18">
                <animateTransform
                  attributeName="transform"
                  type="rotate"
                  from="0 18 18"
                  to="360 18 18"
                  dur="1s"
                  repeatCount="indefinite" />
              </path>
            </g>
          </g>
        </svg>
        Loading...
      `.trim();
    });
    return true;
  }
  return false;
}

overrideLoginLink();

new MutationObserver(overrideLoginLink).observe(
    document.documentElement,
    { childList: true, subtree: true }
);

window.addEventListener("pageshow", overrideLoginLink);

(function(history){
    const push = history.pushState;
    const replace = history.replaceState;

    history.pushState = function () {
        push.apply(history, arguments);
        overrideLoginLink();
    };

    history.replaceState = function () {
        replace.apply(history, arguments);
        overrideLoginLink();
    };
})(window.history);
