const API_BASE = '';

function showToast(message, type = 'success') {
    const toast = document.getElementById('toast');
    toast.textContent = message;
    toast.className = `toast ${type} show`;
    setTimeout(() => {
        toast.classList.remove('show');
    }, 3000);
}

async function apiCall(endpoint, method = 'GET', data = null) {
    const options = {
        method,
        headers: {
            'Content-Type': 'application/json',
        },
    };
    if (data) {
        options.body = JSON.stringify(data);
    }
    const response = await fetch(`${API_BASE}${endpoint}`, options);
    const result = await response.json();
    if (!response.ok) {
        throw new Error(result.error || '请求失败');
    }
    return result;
}

async function loadAccounts() {
    try {
        const accounts = await apiCall('/api/accounts');
        renderAccountsList(accounts);
        updateAccountSelects(accounts);
    } catch (error) {
        console.error('加载账户失败:', error);
    }
}

function renderAccountsList(accounts) {
    const container = document.getElementById('accounts-list');
    if (accounts.length === 0) {
        container.innerHTML = '<p class="empty">暂无账户</p>';
        return;
    }
    container.innerHTML = accounts.map(account => `
        <div class="account-item">
            <div class="account-id">${account.account_id}</div>
            <div class="account-balance">¥${account.balance.toFixed(2)}</div>
            <div class="account-version">版本: ${account.version}</div>
        </div>
    `).join('');
}

function updateAccountSelects(accounts) {
    const selects = [
        document.getElementById('account-select'),
        document.getElementById('from-account'),
        document.getElementById('to-account'),
        document.getElementById('detail-account-select')
    ];
    selects.forEach(select => {
        const currentValue = select.value;
        select.innerHTML = '<option value="">选择账户</option>' +
            accounts.map(a => `<option value="${a.account_id}">${a.account_id}</option>`).join('');
        if (accounts.find(a => a.account_id === currentValue)) {
            select.value = currentValue;
        }
    });
}

async function createAccount(e) {
    e.preventDefault();
    const accountId = document.getElementById('new-account-id').value.trim();
    const initialBalance = parseFloat(document.getElementById('initial-balance').value) || 0;
    try {
        await apiCall('/api/commands/create-account', 'POST', {
            account_id: accountId,
            initial_balance: initialBalance
        });
        showToast(`账户 ${accountId} 创建成功!`);
        document.getElementById('create-form').reset();
        loadAccounts();
    } catch (error) {
        showToast(error.message, 'error');
    }
}

async function depositWithdraw(e) {
    e.preventDefault();
    const accountId = document.getElementById('account-select').value;
    const operationType = document.getElementById('operation-type').value;
    const amount = parseFloat(document.getElementById('amount').value);
    const expectedVersion = parseInt(document.getElementById('expected-version').value);
    try {
        const endpoint = operationType === 'deposit' 
            ? '/api/commands/deposit' 
            : '/api/commands/withdraw';
        await apiCall(endpoint, 'POST', {
            account_id: accountId,
            amount: amount,
            expected_version: expectedVersion
        });
        const action = operationType === 'deposit' ? '存款' : '取款';
        showToast(`${action}成功!`);
        document.getElementById('deposit-withdraw-form').reset();
        loadAccounts();
        const detailSelect = document.getElementById('detail-account-select');
        if (detailSelect.value === accountId) {
            loadAccountDetail(accountId);
        }
    } catch (error) {
        showToast(error.message, 'error');
    }
}

async function transfer(e) {
    e.preventDefault();
    const fromAccount = document.getElementById('from-account').value;
    const toAccount = document.getElementById('to-account').value;
    const amount = parseFloat(document.getElementById('transfer-amount').value);
    const fromExpectedVersion = parseInt(document.getElementById('from-expected-version').value);
    try {
        await apiCall('/api/commands/transfer', 'POST', {
            from_account_id: fromAccount,
            to_account_id: toAccount,
            amount: amount,
            from_expected_version: fromExpectedVersion
        });
        showToast('转账成功!');
        document.getElementById('transfer-form').reset();
        loadAccounts();
        const detailSelect = document.getElementById('detail-account-select');
        if (detailSelect.value === fromAccount || detailSelect.value === toAccount) {
            loadAccountDetail(detailSelect.value);
        }
    } catch (error) {
        showToast(error.message, 'error');
    }
}

async function loadAccountDetail(accountId) {
    if (!accountId) {
        document.getElementById('account-detail').style.display = 'none';
        return;
    }
    try {
        const [account, history] = await Promise.all([
            apiCall(`/api/accounts/${accountId}`),
            apiCall(`/api/accounts/${accountId}/history`)
        ]);
        renderAccountDetail(account, history);
    } catch (error) {
        console.error('加载账户详情失败:', error);
    }
}

function renderAccountDetail(account, history) {
    const container = document.getElementById('account-detail');
    container.style.display = 'block';
    document.getElementById('detail-account-id').textContent = account.account_id;
    document.getElementById('detail-balance').textContent = `¥${account.balance.toFixed(2)}`;
    document.getElementById('detail-version').textContent = account.version;
    
    const snapshotSlider = document.getElementById('snapshot-version');
    snapshotSlider.max = account.version;
    snapshotSlider.value = account.version;
    document.getElementById('snapshot-version-display').textContent = account.version;
    document.getElementById('snapshot-balance').textContent = `¥${account.balance.toFixed(2)}`;
    
    renderEventsHistory(history);
}

function renderEventsHistory(events) {
    const container = document.getElementById('events-history');
    if (events.length === 0) {
        container.innerHTML = '<p class="empty">暂无事件记录</p>';
        return;
    }
    container.innerHTML = events.map(event => {
        let dataStr = '';
        if (event.type === 'AccountCreated') {
            dataStr = `初始余额: ¥${event.data.initial_balance.toFixed(2)}`;
        } else if (event.type === 'MoneyDeposited' || event.type === 'MoneyWithdrawn') {
            dataStr = `金额: ¥${event.data.amount.toFixed(2)}`;
        } else if (event.type === 'MoneyTransferred') {
            if (event.data.direction === 'out') {
                dataStr = `转出 ¥${event.data.amount.toFixed(2)} 至 ${event.data.target_account_id}`;
            } else {
                dataStr = `从 ${event.data.source_account_id} 转入 ¥${event.data.amount.toFixed(2)}`;
            }
        }
        return `
            <div class="event-item ${event.type}">
                <div class="event-type">${getEventTypeName(event.type)}</div>
                <div class="event-data">${dataStr}</div>
                <div class="event-meta">版本: ${event.version} | ${new Date(event.timestamp).toLocaleString()}</div>
            </div>
        `;
    }).join('');
}

function getEventTypeName(type) {
    const names = {
        'AccountCreated': '🆕 账户创建',
        'MoneyDeposited': '💰 存款',
        'MoneyWithdrawn': '💸 取款',
        'MoneyTransferred': '🔄 转账'
    };
    return names[type] || type;
}

async function loadSnapshot(accountId, version) {
    try {
        const snapshot = await apiCall(`/api/accounts/${accountId}/snapshot?version=${version}`);
        document.getElementById('snapshot-balance').textContent = `¥${snapshot.balance.toFixed(2)}`;
    } catch (error) {
        console.error('加载快照失败:', error);
    }
}

document.addEventListener('DOMContentLoaded', () => {
    loadAccounts();
    
    document.getElementById('create-form').addEventListener('submit', createAccount);
    document.getElementById('deposit-withdraw-form').addEventListener('submit', depositWithdraw);
    document.getElementById('transfer-form').addEventListener('submit', transfer);
    
    document.getElementById('detail-account-select').addEventListener('change', (e) => {
        loadAccountDetail(e.target.value);
    });
    
    document.getElementById('snapshot-version').addEventListener('input', (e) => {
        const version = e.target.value;
        document.getElementById('snapshot-version-display').textContent = version;
        const accountId = document.getElementById('detail-account-select').value;
        if (accountId) {
            loadSnapshot(accountId, version);
        }
    });
    
    document.getElementById('account-select').addEventListener('change', async (e) => {
        if (e.target.value) {
            try {
                const account = await apiCall(`/api/accounts/${e.target.value}`);
                document.getElementById('expected-version').value = account.version;
            } catch (error) {
                console.error('获取账户版本失败:', error);
            }
        }
    });
    
    document.getElementById('from-account').addEventListener('change', async (e) => {
        if (e.target.value) {
            try {
                const account = await apiCall(`/api/accounts/${e.target.value}`);
                document.getElementById('from-expected-version').value = account.version;
            } catch (error) {
                console.error('获取账户版本失败:', error);
            }
        }
    });
    
    setInterval(loadAccounts, 5000);
});
