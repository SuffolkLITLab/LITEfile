(() => {
    document.querySelectorAll('[data-feedback-form]').forEach(form => {
        form.addEventListener('submit', async event => {
            event.preventDefault();
            const section = form.closest('[data-inline-feedback]');
            const button = form.querySelector('button[type="submit"]');
            const failure = section.querySelector('[data-feedback-failure]');
            failure.hidden = true;
            button.disabled = true;
            try {
                const response = await fetch(form.action, {
                    method: 'POST',
                    body: new FormData(form),
                    headers: {
                        'Accept': 'application/json'
                    },
                    credentials: 'same-origin'
                });
                const result = await response.json();
                if (response.ok && result.success) {
                    form.hidden = true;
                    const success = section.querySelector('[data-feedback-success]');
                    success.hidden = false;
                    success.focus();
                } else if (result.form_html) {
                    form.innerHTML = result.form_html;
                    form.querySelector('[data-feedback-errors]')?.focus();
                } else {
                    throw new Error('Feedback was not saved');
                }
            } catch {
                failure.hidden = false;
                failure.focus();
            } finally {
                button.disabled = false;
            }
        });
    });
})();