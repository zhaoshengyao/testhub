// 浏览器端录制脚本
// 使用方法：在浏览器控制台粘贴并执行，或保存为书签脚本

class TestHubRecorder {
    constructor(sessionId, apiBase) {
        this.sessionId = sessionId;
        let inferredApiBase = '';
        const scriptSrc = document.currentScript && document.currentScript.src;
        if (scriptSrc) {
            try {
                const scriptUrl = new URL(scriptSrc);
                inferredApiBase = `${scriptUrl.protocol}//${scriptUrl.host}/api/ui-automation`;
            } catch (e) {
                // Ignore parse errors and continue with runtime fallbacks.
            }
        }
        if (!inferredApiBase && window.__TESTHUB_API_BASE__) {
            inferredApiBase = String(window.__TESTHUB_API_BASE__).replace(/\/+$/, '') + '/ui-automation';
        }
        if (!inferredApiBase && window.location && window.location.origin) {
            inferredApiBase = `${window.location.origin}/api/ui-automation`;
        }
        if (!inferredApiBase) {
            inferredApiBase = '/api/ui-automation';
        }
        this.apiBase = apiBase || inferredApiBase;
        this.events = [];
        this.sequence = 1;
        this.isRecording = false;
        this.init();
    }

    init() {
        console.log('TestHub Recorder initialized');
        console.log(`Session ID: ${this.sessionId}`);
        console.log(`API Base: ${this.apiBase}`);
    }

    start() {
        if (this.isRecording) {
            console.log('Already recording');
            return;
        }

        this.isRecording = true;
        this.events = [];
        this.sequence = 1;

        // 监听点击事件
        document.addEventListener('click', this.handleClick.bind(this), true);
        
        // 监听输入事件
        document.addEventListener('input', this.handleInput.bind(this), true);
        
        // 监听变更事件
        document.addEventListener('change', this.handleChange.bind(this), true);
        
        // 监听页面导航
        window.addEventListener('beforeunload', this.handleNavigate.bind(this), true);

        console.log('Recording started. Perform actions on the page.');
    }

    stop() {
        if (!this.isRecording) {
            console.log('Not recording');
            return;
        }

        this.isRecording = false;

        // 移除事件监听器
        document.removeEventListener('click', this.handleClick.bind(this), true);
        document.removeEventListener('input', this.handleInput.bind(this), true);
        document.removeEventListener('change', this.handleChange.bind(this), true);
        window.removeEventListener('beforeunload', this.handleNavigate.bind(this), true);

        console.log('Recording stopped.');
        console.log(`Recorded ${this.events.length} events:`);
        console.log(JSON.stringify(this.events, null, 2));

        // 保存到localStorage以便后续使用
        localStorage.setItem('testhub_recording_events', JSON.stringify(this.events));
        console.log('Events saved to localStorage. Use TestHubRecorder.getEvents() to retrieve them.');
    }

    handleClick(event) {
        if (!this.isRecording) return;

        const target = event.target;
        const eventData = {
            event_type: 'click',
            timestamp: Date.now(),
            page_url: window.location.href,
            locator: this.generateLocator(target),
            element_meta: this.getElementMeta(target),
            extra: {
                x: event.clientX,
                y: event.clientY
            }
        };

        this.events.push(eventData);
        this.sequence++;
        console.log(`Recorded click event #${this.sequence - 1}`);
    }

    handleInput(event) {
        if (!this.isRecording) return;

        const target = event.target;
        const eventData = {
            event_type: 'input',
            timestamp: Date.now(),
            page_url: window.location.href,
            locator: this.generateLocator(target),
            input_value: target.value,
            element_meta: this.getElementMeta(target)
        };

        this.events.push(eventData);
        this.sequence++;
        console.log(`Recorded input event #${this.sequence - 1}`);
    }

    handleChange(event) {
        if (!this.isRecording) return;

        const target = event.target;
        const eventData = {
            event_type: 'change',
            timestamp: Date.now(),
            page_url: window.location.href,
            locator: this.generateLocator(target),
            input_value: target.value,
            element_meta: this.getElementMeta(target)
        };

        this.events.push(eventData);
        this.sequence++;
        console.log(`Recorded change event #${this.sequence - 1}`);
    }

    handleNavigate(event) {
        if (!this.isRecording) return;

        const eventData = {
            event_type: 'navigate',
            timestamp: Date.now(),
            page_url: window.location.href,
            extra: {
                next_url: event.target.location.href
            }
        };

        this.events.push(eventData);
        this.sequence++;
        console.log(`Recorded navigate event #${this.sequence - 1}`);
    }

    generateLocator(element) {
        // 优先使用data-testid
        const dataTestId = element.getAttribute('data-testid');
        if (dataTestId) {
            return {
                strategy: 'css',
                value: `[data-testid="${dataTestId}"]`
            };
        }

        // 优先使用id
        const id = element.id;
        if (id && !id.includes(':')) {
            return {
                strategy: 'id',
                value: id
            };
        }

        // 优先使用aria-label
        const ariaLabel = element.getAttribute('aria-label');
        if (ariaLabel) {
            return {
                strategy: 'css',
                value: `[aria-label="${ariaLabel}"]`
            };
        }

        // 生成CSS路径
        const cssPath = this.generateCssPath(element);
        if (cssPath) {
            return {
                strategy: 'css',
                value: cssPath
            };
        }

        // 生成XPath
        const xpath = this.generateXPath(element);
        return {
            strategy: 'xpath',
            value: xpath
        };
    }

    generateCssPath(element) {
        if (element.tagName === 'HTML') {
            return 'html';
        }

        let path = [];
        let current = element;

        while (current && current.tagName !== 'HTML') {
            let selector = current.tagName.toLowerCase();
            
            // 添加类名
            if (current.classList.length > 0) {
                const classes = Array.from(current.classList).filter(cls => !cls.includes(' ')).join('.');
                if (classes) {
                    selector += `.${classes}`;
                }
            }

            // 添加nth-of-type
            const siblings = Array.from(current.parentElement.children).filter(child => child.tagName === current.tagName);
            if (siblings.length > 1) {
                const index = siblings.indexOf(current) + 1;
                selector += `:nth-of-type(${index})`;
            }

            path.unshift(selector);
            current = current.parentElement;
        }

        return path.join(' > ');
    }

    generateXPath(element) {
        if (element.tagName === 'HTML') {
            return '/html';
        }

        let path = [];
        let current = element;

        while (current && current.tagName !== 'HTML') {
            let index = 1;
            let sibling = current.previousSibling;

            while (sibling) {
                if (sibling.nodeType === 1 && sibling.tagName === current.tagName) {
                    index++;
                }
                sibling = sibling.previousSibling;
            }

            const tagName = current.tagName.toLowerCase();
            path.unshift(`${tagName}[${index}]`);
            current = current.parentElement;
        }

        return '/' + path.join('/');
    }

    getElementMeta(element) {
        return {
            tag: element.tagName,
            id: element.id,
            classes: Array.from(element.classList),
            text: element.textContent ? element.textContent.trim() : '',
            data_testid: element.getAttribute('data-testid'),
            aria_label: element.getAttribute('aria-label'),
            type: element.type || '',
            name: element.name || ''
        };
    }

    getEvents() {
        return this.events;
    }

    async saveEvents() {
        if (this.events.length === 0) {
            console.log('No events to save');
            return;
        }

        try {
            const response = await fetch(`${this.apiBase}/recordings/${this.sessionId}/events/`, {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json'
                },
                body: JSON.stringify({ events: this.events })
            });

            if (response.ok) {
                console.log('Events saved successfully');
            } else {
                console.error('Failed to save events:', await response.json());
            }
        } catch (error) {
            console.error('Error saving events:', error);
        }
    }

    async saveAsTestCase(name, description = '', priority = 'medium') {
        if (this.events.length === 0) {
            console.log('No events to save as test case');
            return;
        }

        try {
            const response = await fetch(`${this.apiBase}/recordings/${this.sessionId}/save-as-testcase/`, {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json'
                },
                body: JSON.stringify({
                    name,
                    description,
                    priority,
                    events: this.events
                })
            });

            if (response.ok) {
                const testCase = await response.json();
                console.log('Test case saved successfully:');
                console.log(testCase);
                return testCase;
            } else {
                console.error('Failed to save test case:', await response.json());
            }
        } catch (error) {
            console.error('Error saving test case:', error);
        }
    }
}

// 使用示例：
// const recorder = new TestHubRecorder('session-id-here');
// recorder.start();
// // 执行操作...
// recorder.stop();
// recorder.saveAsTestCase('测试用例名称', '测试用例描述');

// 导出到全局变量
window.TestHubRecorder = TestHubRecorder;
console.log('TestHubRecorder is available. Use: new TestHubRecorder(sessionId)');
