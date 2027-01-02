import os
from datetime import datetime
from functools import wraps
from urllib.parse import unquote
from flask import (
    Flask, render_template, jsonify, request,
    redirect, url_for, session, g
)
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from flask_caching import Cache
import database as db
app = Flask(__name__)

@app.after_request
def _no_cache_html(response):
    try:
        ct = response.headers.get('Content-Type','')
        if ('text/html' in ct) or ('application/json' in ct):
            response.headers['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
            response.headers['Pragma'] = 'no-cache'
            response.headers['Expires'] = '0'
    except Exception:
        pass
    return response

# ── Rate Limiting & Cache ─────────────────────────────────────────────────────
limiter = Limiter(
    app=app,
    key_func=get_remote_address,
    default_limits=[]
)
cache = Cache(app, config={'CACHE_TYPE': 'SimpleCache'})
# SECRET_KEY: usada pra assinar cookies de sessão.
# Em produção, defina via variável de ambiente FLASK_SECRET.
# Em dev, geramos uma chave estável a partir do filesystem.
_SECRET_FILE = os.path.join(os.path.dirname(__file__), '.secret_key')
if 'FLASK_SECRET' in os.environ:
    app.secret_key = os.environ['FLASK_SECRET']
else:
    if not os.path.exists(_SECRET_FILE):
        with open(_SECRET_FILE, 'wb') as f:
            f.write(os.urandom(32))
    with open(_SECRET_FILE, 'rb') as f:
        app.secret_key = f.read()
# Sessão dura 1 dia (mais seguro em máquinas compartilhadas do call center)
app.permanent_session_lifetime = 60 * 60 * 24
# Cookies de sessão mais seguros
_is_prod = 'FLASK_SECRET' in os.environ  # em produção a secret vem do ambiente
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,                # JS não acessa o cookie (anti-XSS)
    SESSION_COOKIE_SAMESITE='Lax',               # mitiga CSRF
    SESSION_COOKIE_SECURE=_is_prod,              # só envia o cookie por HTTPS em produção
)
# Em produção, força HTTPS (redireciona http -> https)
@app.before_request
def _force_https():
    if _is_prod and not request.is_secure:
        # Railway/proxies mandam o protocolo original neste header
        proto = request.headers.get('X-Forwarded-Proto', 'http')
        if proto != 'https':
            url = request.url.replace('http://', 'https://', 1)
            return redirect(url, code=301)
UNITS_FALLBACK = ["PARÁ", "MANAUS", "MANOA", "SÃO LUIZ", "FORTALEZA", "AÇÃO"]
def _units():
    """Unidades que ESTA pessoa pode ver.

    Sem sessao (API externa, boot do servidor) ou para qualquer papel que
    nao seja 'personalizado', devolve a lista inteira — o comportamento de
    sempre. Por isso filtrar aqui nao afeta o Power BI nem o Fechamento.
    """
    try:
        todas = [u['nome'] for u in db.get_unidades()] or UNITS_FALLBACK
    except Exception:
        todas = UNITS_FALLBACK
    try:
        if session.get('role') != 'personalizado':
            return todas
        livres = {str(x).strip().upper()
                  for x in (_perm_sessao().get('unidades') or [])}
        return [u for u in todas if u.strip().upper() in livres]
    except Exception:
        return todas


def _units_resumo():
    """As unidades que o Resumo Geral desenha.

    Vale SO para o painel. Quem e 'personalizado' e nao marcou nenhuma
    unidade ve o Resumo inteiro — antes via a tela vazia, porque lista em
    branco queria dizer "nenhuma". Marcar uma unidade volta a limitar.
    Entrar na tela de uma unidade continua decidido pelo _units(), que NAO
    muda: em branco ali segue significando "nenhuma".
    """
    try:
        if session.get('role') != 'personalizado':
            return _units()
        if (_perm_sessao().get('unidades') or []):
            return _units()
        return [u['nome'] for u in db.get_unidades()] or UNITS_FALLBACK
    except Exception:
        return _units()

# Prefixo de "unidade" reservada para Leads Recebidos (uma por unidade real).
# Reusa a tabela appointments (rows é JSON), então não precisa de migração.
# Ex.: os leads de PARÁ ficam armazenados sob a unit "LEADS::PARÁ".
LEADS_PREFIX = "LEADS::"
# "Unidade" reservada do Acompanhamento Unidades (uma linha por bairro, por dia)
ACOMP_UNIT = "ACOMP::GERAL"
# O fechamento do dia guarda o preenchimento aqui, no mesmo esquema.
FECH_UNIT  = "FECH::GERAL"

# ── A tela "AGENDAMENTOS P SÁBADO" ──────────────────────────────────────────
# Ela e uma unidade de verdade no cadastro — e assim que a tela abre, salva e
# le, e por isso NAO entra na lista de reservadas acima. Mas para o painel ela
# nao existe: cada linha dela diz, no campo "uni", a qual unidade aquele
# agendamento pertence, e e la que o numero tem que aparecer. A traducao
# acontece so na LEITURA; no banco nada muda.
# Quem decide quais unidades agendam para um dia fixo e o CADASTRO, pelo campo
# "agendamento para". Antes era o nome escrito a mao aqui — bastou renomear a
# unidade para tudo desligar calado. Agora a unidade carrega a propria marca.
def _dias_agend():
    """nome da unidade -> dia da semana que ela agenda. '' = unidade comum."""
    try:
        return {u['nome']: str(u.get('agend_dia') or '')
                for u in (db.get_unidades() or [])}
    except Exception:
        return {}


def _eh_agend_dia(nome, mapa=None):
    """A unidade agenda para um dia fixo? Passe o 'mapa' quando for perguntar
    varias vezes seguidas, para nao ir ao banco a cada pergunta."""
    m = mapa if mapa is not None else _dias_agend()
    return bool(m.get(nome or ''))

def _redistribui_sabado(appts):
    """Tira da soma os lancamentos das unidades de dia fixo.

    Decisao de 24/11: o que e lancado numa unidade que agenda para um dia fixo
    (o "AGENDAMENTO SABADO") NAO soma com os agendamentos das outras unidades.
    Antes esta funcao dissolvia o registro do sabado dentro de PARA, MANAUS e
    companhia; agora ela deixa esse registro de fora de tudo que soma — cartao
    "Agendamentos do dia", Ranking de Lideres, Acompanhamento TMK e Power BI.

    A coluna UNIDADE continua gravada em cada linha e continua alimentando a
    caixa do sabado no Fechamento, que le a tela direto. Ela so nao entra mais
    na conta das outras unidades.

    O nome da funcao ficou como estava de proposito: ela e chamada em quatro
    lugares do app.py, e mexer em quatro lugares e quatro chances de derrubar
    o sistema. O que mudou foi o que ela faz, nao quem a chama.
    """
    if not appts:
        return appts
    dias = _dias_agend()          # uma leitura so, nao uma por registro
    return [a for a in appts if not dias.get(a.get('unit') or '')]
MONTHS = ["JANEIRO", "FEVEREIRO", "MARÇO", "ABRIL", "MAIO", "JUNHO",
          "JULHO", "AGOSTO", "SETEMBRO", "OUTUBRO", "NOVEMBRO", "DEZEMBRO"]
TIME_SLOTS = [
    {"key": "08-09", "label": "08H-09H"}, {"key": "09-10", "label": "09H-10H"},
    {"key": "10-11", "label": "10H-11H"}, {"key": "11-12", "label": "11H-12H"},
    {"key": "12-13", "label": "12H-13H"}, {"key": "13-14", "label": "13H-14H"},
    {"key": "14-15", "label": "14H-15H"}, {"key": "15-16", "label": "15H-16H"},
    {"key": "16-17", "label": "16H-17H"}, {"key": "17-18", "label": "17H-18H"},
    {"key": "18-19", "label": "18H-19H"}, {"key": "19-20", "label": "19H-20H"},
    {"key": "20-21", "label": "20H-21H"},
]
# ── Helpers ───────────────────────────────────────────────────────────────────
def _err(msg, code=400):
    return jsonify({'error': msg}), code
def _valid_date(s):
    if not isinstance(s, str):
        return False
    try:
        datetime.strptime(s, "%Y-%m-%d")
        return True
    except ValueError:
        return False
def _valid_unit(u):
    return isinstance(u, str) and u in _units()
def _wants_json():
    """True se a request parece API (JSON). Usado para escolher 401 vs redirect."""
    if request.path.startswith('/api/'):
        return True
    accept = request.headers.get('Accept', '')
    return 'application/json' in accept
def login_required(view):
    """Bloqueia acesso a quem não estiver logado.
    Páginas: redireciona pra /login. APIs: retorna 401 JSON."""
    @wraps(view)
    def wrapper(*args, **kwargs):
        if 'user_id' not in session:
            if _wants_json():
                return _err('Não autenticado.', 401)
            return redirect(url_for('login', next=request.path))
        return view(*args, **kwargs)
    return wrapper
# Quem administra o sistema: abre as telas de Ajustes e as rotas por tras
# delas. 'ambos' NAO entra aqui — aquilo e "as duas equipes", nao "o sistema".
PAPEIS_ADMIN = ('admin', 'all')

def admin_required(view):
    """Restringe a rota a quem administra o sistema.

    Entram 'admin' e 'all' (Acesso total). Decisao de 26/11: o menu ja
    mostrava Ajustes para quem tem Acesso total, e essas pessoas batiam numa
    porta fechada, sem explicacao nenhuma. Agora a porta abre.

    Isso inclui a tela de Usuarios: criar, apagar e trocar senha. Acesso
    total quer dizer total.

    Páginas: redireciona pro dashboard. APIs: retorna 403 JSON."""
    @wraps(view)
    def wrapper(*args, **kwargs):
        if 'user_id' not in session:
            if _wants_json():
                return _err('Não autenticado.', 401)
            return redirect(url_for('login', next=request.path))
        if session.get('role') not in PAPEIS_ADMIN:
            if _wants_json():
                return _err('Acesso restrito a administradores.', 403)
            return redirect(url_for('dashboard'))
        return view(*args, **kwargs)
    return wrapper
# ── Somente visualização ────────────────────────────────────────────────────
# Quem tem este papel consulta TUDO e nao escreve NADA. Nao e uma equipe nova:
# e uma trava por cima de qualquer area. Por isso ele nao entra no
# _team_access_guard — la ele simplesmente passa — e sim num guarda proprio,
# que olha o METODO da requisicao em vez de olhar o endereco.
PAPEL_VISUAL = 'visual'

# Disponibiliza o nome do usuário pra todos os templates
@app.context_processor
def inject_user():
    return {
        'current_user': session.get('username'),
        'current_user_id': session.get('user_id'),
        'current_role': session.get('role', 'all'),
        'so_leitura': session.get('role') == PAPEL_VISUAL,
        'pode': _pode_tela,
        'pode_conf': _pode_conf,
    }
# ── Acesso personalizado ─────────────────────────────────────────────────────
def _perm_sessao():
    """O acesso personalizado desta pessoa, lido uma vez por requisicao.

    Fica em 'g' e nao na sessao de proposito: assim, mudar o acesso de
    alguem vale no proximo clique dela, sem precisar sair e entrar.
    """
    if not hasattr(g, '_perm_cache'):
        try:
            g._perm_cache = db.get_user_permissoes(session.get('user_id')) or {}
        except Exception:
            g._perm_cache = {}
    return g._perm_cache


def _pode_tela(chave):
    """Para o menu do base.html: True se esta pessoa pode ver aquela tela.
    Quem nao e 'personalizado' ve o menu de sempre."""
    try:
        if session.get('role') != 'personalizado':
            return True
        return str(chave).strip().lower() in {
            str(t).strip().lower() for t in (_perm_sessao().get('telas') or [])}
    except Exception:
        return True


def _pode_conf(chave):
    """Para o menu da Confirmacao: 'geral' (Analise Geral) e 'equipe'.

    Essas duas nao estao na lista 'telas' — sao campos proprios do cadastro,
    entao o _pode_tela sempre diria False para elas. Daqui sai o que a barra
    mostra; quem barra o acesso de verdade continua sendo o
    _guarda_personalizado.
    """
    try:
        if session.get('role') != 'personalizado':
            return True
        return bool(_perm_sessao().get('conf_' + str(chave).strip().lower()))
    except Exception:
        return True

# Endereco da tela -> chave marcada no cadastro. A ordem importa:
# '/acompanhamento-tmk' tem de vir ANTES de '/acompanhamento'.
PERM_ROTAS = (
    ('/acompanhamento-tmk', 'acompanhamento'),
    ('/acompanhamento',     'acompanhamento'),
    ('/faltas',             'faltas'),
    ('/punicoes',           'punicoes'),
    ('/leads-recebidos',    'leads'),
    ('/leads-hxh',          'leadshh'),
    ('/fechamento',         'fechamento'),
    ('/troca-crm',          'crm'),
    ('/indicacoes',         'crm'),
    ('/employees',          'funcionarios'),
    ('/configuracao',       'ajustes'),
)


def _casa_personalizado():
    """Para onde mandar quem foi barrado.

    Nunca devolve uma tela que a pessoa TAMBEM nao pode ver. Antes o
    barrado ia sempre para o painel; agora que o painel virou marcavel,
    isso seria redirecionamento em circulo e a pagina nunca carregaria.
    """
    if _pode_tela('resumo'):
        return '/'
    us = _units()
    if us:
        return '/unit/' + quote(us[0], safe='')
    for prefixo, chave in PERM_ROTAS:
        if _pode_tela(chave):
            return prefixo
    p = _perm_sessao()
    if p.get('conf_geral'):
        return '/confirmacao'
    for a in (p.get('atendentes') or []):
        nome = str(a).strip()
        if nome:
            return '/confirmacao/' + quote(nome, safe='')
    return '/'      # nada liberado: o painel vazio, que nao redireciona


def _casa_confirmacao():
    """Para onde mandar quem foi barrado DENTRO da Confirmacao.

    Fica na Confirmacao: Analise Geral se tiver, senao a primeira atendente
    liberada que existe no cadastro. So se nao tiver nada da Confirmacao cai
    na casa geral. Antes ia sempre para a casa geral, que testa primeiro as
    telas do agendamento — quem tinha Troca CRM marcada era jogada para la.
    """
    if _perm_sessao().get('conf_geral'):
        return '/confirmacao'
    for nome in _atendentes():
        if str(nome).strip():
            return '/confirmacao/' + quote(str(nome).strip(), safe='')
    return _casa_personalizado()


def _guarda_personalizado(path):
    """Fecha as telas que esta pessoa nao marcou. None = pode passar.

    So as PAGINAS. As rotas /api/ ficam abertas porque varias delas
    alimentam telas que ela PODE ver — a lista de funcionarios monta o
    Hora a Hora, por exemplo.
    """
    perm = _perm_sessao()

    if path == '/' and not _pode_tela('resumo'):
        casa = _casa_personalizado()
        if casa == '/':
            return None          # nao sobrou para onde ir: painel vazio
        return redirect(casa)

    for prefixo, chave in PERM_ROTAS:
        if path == prefixo or path.startswith(prefixo + '/'):
            if _pode_tela(chave):
                return None
            if _wants_json():
                return _err('Sem permissao para esta tela.', 403)
            return redirect(_casa_personalizado())

    if path.startswith('/confirmacao'):
        if path in ('/confirmacao', '/confirmacao/'):
            if perm.get('conf_geral'):
                return None
        else:
            nome = unquote(path[len('/confirmacao/'):]).strip().upper()
            livres = {str(a).strip().upper() for a in (perm.get('atendentes') or [])}
            if nome in livres:
                return None
        if _wants_json():
            return _err('Sem permissao para esta tela.', 403)
        return redirect(_casa_confirmacao())

        return None


@app.before_request
def _sincroniza_papel():
    """O papel vive no cookie, gravado no login. Sem isto, mudar o acesso de
    alguem que ja esta logado so valeria quando ela saisse e entrasse — e
    ninguem avisa a pessoa disso. Confere no banco no maximo 1x por minuto,
    entao nao pesa."""
    if 'user_id' not in session:
        return
    agora = int(time.time())
    try:
        if agora - int(session.get('papel_em') or 0) < 60:
            return
    except (TypeError, ValueError):
        pass
    try:
        u = db.get_user_by_username(session.get('username'))
        if u:
            session['role'] = u.get('role', 'all')
        session['papel_em'] = agora
    except Exception:
        pass
# ── O bloqueio do "somente visualizacao" ────────────────────────────────────
# Oito linhas que valem para o sistema INTEIRO, inclusive para as rotas que
# ainda nao existem. Esconder botao na tela e conforto; quem impede de verdade
# e isto aqui, porque mora antes de qualquer rota e nao depende de ninguem
# lembrar de nada. Leitura (GET, HEAD) passa; escrita para em 403.
METODOS_ESCRITA = ('POST', 'PUT', 'PATCH', 'DELETE')

@app.before_request
def _guarda_somente_visualizacao():
    if session.get('role') != PAPEL_VISUAL:
        return
    if request.method not in METODOS_ESCRITA:
        return
    p = request.path or '/'
    if p.startswith('/login') or p == '/logout':
        return                      # entrar e sair continuam funcionando
    if _wants_json():
        return _err('Este acesso é somente visualização.', 403)
    return redirect(url_for('dashboard'))


# ── Controle de acesso por equipe (agendamento x confirmacao) ────────────────
@app.before_request
def _team_access_guard():
    role = session.get('role', 'all')
    if role in ('all', 'admin', 'ambos'):
        return
    path = request.path or '/'
    if path.startswith('/static') or path.startswith('/login') or path == '/logout' or path.startswith('/api/stats_publicas'):
        return
    if role == 'confirmacao':
        allowed = (path.startswith('/confirmacao')
                   or path.startswith('/api/confirmacoes')
                   or path.startswith('/api/inclusoes')
                   or (path.startswith('/api/appointments') and request.method == 'GET'))
        if not allowed:
            if _wants_json():
                return _err('Sem permissao para esta area.', 403)
            return redirect(url_for('confirmacao_analise'))
    elif role == 'agendamento':
        if path.startswith('/confirmacao') or path.startswith('/api/confirmacoes'):
            if _wants_json():
                return _err('Sem permissao para esta area.', 403)
            return redirect(url_for('dashboard'))
    elif role == 'personalizado':
        return _guarda_personalizado(path)
# ── Handlers globais de erro ──────────────────────────────────────────────────
@app.errorhandler(404)
def _not_found(_):
    if _wants_json():
        return _err('Recurso não encontrado', 404)
    return ('Página não encontrada', 404)
@app.errorhandler(500)
def _server_error(_):
    return _err('Erro interno do servidor', 500)
@app.errorhandler(429)
def _too_many_requests(e):
    """Mostra uma tela amigável quando o limite de tentativas é excedido."""
    if _wants_json():
        return _err('Muitas tentativas. Aguarde um momento e tente novamente.', 429)
    return render_template('rate_limit.html'), 429
# ── Login / Logout ────────────────────────────────────────────────────────────
@app.route('/login', methods=['GET', 'POST'])
@limiter.limit("5 per minute")
def login():
    error = None
    if request.method == 'POST':
        username = (request.form.get('username') or '').strip()
        password = request.form.get('password') or ''
        user = db.verify_password(username, password)
        if user:
            session.permanent = True
            session['user_id'] = user['id']
            session['username'] = user['username']
            session['role'] = user.get('role', 'all')
            team = request.form.get('team', '')
            next_url = request.args.get('next', '')
            role = user.get('role', 'all')
            if team == 'confirmacao' or role == 'confirmacao':
                next_url = '/confirmacao'
            elif next_url and next_url.startswith('/'):
                pass
            else:
                next_url = url_for('dashboard')
            return redirect(next_url)
        error = 'Usuário ou senha incorretos.'
    return render_template('login.html', error=error)
@app.route('/api/stats_publicas')
def api_stats_publicas():
    """Rota PÚBLICA (sem login) para a landing. Devolve apenas 3 totais somados
    (leads, agendamentos, comparecimentos), sem expor nenhum dado individual."""
    try:
        return jsonify(db.get_stats_publicas())
    except Exception:
        # Se algo falhar, devolve zeros em vez de erro (a landing é pública)
        return jsonify({'leads': 0, 'agendamentos': 0, 'comparecimentos': 0})
@app.route('/logout')
def logout():
    session.clear()
    return redirect(url_for('login'))
# ── Páginas ───────────────────────────────────────────────────────────────────
@app.route('/')
def dashboard():
    # Entrada do site: visitante vê a landing institucional; logado vê o dashboard.
    if 'user_id' not in session:
        return render_template('landing.html')
    return render_template('dashboard.html')

@app.route('/site')
def site_institucional():
    # Pagina institucional acessivel mesmo logado (botao HOME)
    return render_template('landing.html')

@app.route('/privacidade-extensao')
def privacidade_extensao():
    # Pagina PUBLICA (sem login): e o link da politica na Chrome Web Store
    return render_template('privacidade_extensao.html')
@app.route('/google6b296435c4715c91.html')
def google_site_verification():
    return 'google-site-verification: google6b296435c4715c91.html', 200, {'Content-Type': 'text/html; charset=utf-8'}

@app.route('/sitemap.xml')
def sitemap_xml():
    xml = ('<?xml version="1.0" encoding="UTF-8"?>\n'
           '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
           '  <url><loc>https://connectingsales.com.br/</loc><changefreq>weekly</changefreq><priority>1.0</priority></url>\n'
           '</urlset>\n')
    return xml, 200, {'Content-Type': 'application/xml; charset=utf-8'}

@app.route('/robots.txt')
def robots_txt():
    txt = ('User-agent: *\n'
           'Disallow: /api/\n'
           'Disallow: /unit/\n'
           'Disallow: /employees\n'
           'Disallow: /users\n'
           'Disallow: /login\n'
           'Disallow: /confirmacao\n'
           'Sitemap: https://connectingsales.com.br/sitemap.xml\n')
    return txt, 200, {'Content-Type': 'text/plain; charset=utf-8'}
@app.route('/unit/<path:unit_name>')
@login_required
def unit_schedule(unit_name):
    unit_name = unquote(unit_name)
    if not _valid_unit(unit_name):
        return _err(f'Unidade inválida: {unit_name}', 404)
    # O dia vai para a tela: e ele que liga a coluna UNIDADE, a caixa
    # DATA DE AGENDAMENTO e o acumulado do rodape.
    return render_template('unit.html', unit=unit_name,
                           agend_dia=_dias_agend().get(unit_name, ''))
@app.route('/unit/<path:unit_name>/leads')
@login_required
def leads_page(unit_name):
    unit_name = unquote(unit_name)
    if not _valid_unit(unit_name):
        return _err(f'Unidade inválida: {unit_name}', 404)
    return render_template('leads.html', unit=unit_name)
@app.route('/employees')
@login_required
def employees_page():
    return render_template('employees.html')
@app.route('/users')
@admin_required
def users_page():
    return render_template('users.html')
# ── API: Usuários ─────────────────────────────────────────────────────────────
@app.route('/api/users', methods=['GET'])
@login_required
def api_list_users():
    return jsonify(db.list_users())
@app.route('/api/users', methods=['POST'])
@admin_required
def api_create_user():
    data = request.get_json(silent=True) or {}
    try:
        uid = db.create_user(data.get('username'), data.get('password'), data.get('role'))
        return jsonify({'id': uid, 'username': data['username'].strip()}), 201
    except ValueError as e:
        return _err(str(e))
@app.route('/api/users/<int:uid>', methods=['DELETE'])
@admin_required
def api_delete_user(uid):
    # Proteção: não permite deletar a si mesmo (evita ficar sem acesso)
    if uid == session.get('user_id'):
        return _err('Você não pode excluir o próprio usuário.', 403)
    # Proteção: precisa sobrar pelo menos 1 usuário
    if db.count_users() <= 1:
        return _err('Não é possível excluir o último usuário do sistema.', 403)
    db.delete_user(uid)
    return jsonify({'ok': True})
@app.route('/api/users/<int:uid>/password', methods=['POST'])
@login_required
def api_change_password(uid):
    # Admin pode trocar a senha de qualquer usuário.
    # Não-admin só pode trocar a PRÓPRIA senha.
    is_admin = session.get('role') in PAPEIS_ADMIN
    if not is_admin and uid != session.get('user_id'):
        return _err('Você só pode alterar a sua própria senha.', 403)
    data = request.get_json(silent=True) or {}
    try:
        db.change_password(uid, data.get('password'))
        return jsonify({'ok': True})
    except ValueError as e:
        return _err(str(e))
# ── API: Funcionários ─────────────────────────────────────────────────────────
@app.route('/api/employees', methods=['GET'])
@login_required
def api_employees():
    unit = request.args.get('unit')
    if unit:
        unit = unquote(unit)
    if unit and not _valid_unit(unit):
        return _err(f'Unidade inválida: {unit}')
    active = request.args.get('active')
    active_bool = None
    if active == 'true':
        active_bool = True
    elif active == 'false':
        active_bool = False
    return jsonify(db.get_employees(unit=unit, active=active_bool))
@app.route('/api/employees', methods=['POST'])
@login_required
def api_create_employee():
    data = request.get_json(silent=True) or {}
    name = (data.get('name') or '').strip()
    unit = data.get('unit')
    active = bool(data.get('active', True))
    funcao = (data.get('funcao') or 'ATENDENTE').strip().upper()
    if funcao not in ('ATENDENTE', 'LIDER'):
        funcao = 'ATENDENTE'
    if not name:
        return _err('Campo "name" é obrigatório')
    if not _valid_unit(unit):
        return _err(f'Campo "unit" inválido. Use um de: {_units()}')
    eid = db.create_employee(name, unit, active, funcao=funcao)
    return jsonify({'id': eid, 'name': name, 'unit': unit, 'active': active, 'funcao': funcao}), 201
@app.route('/api/employees/<int:eid>', methods=['DELETE'])
@login_required
def api_delete_employee(eid):
    hard = request.args.get('hard') == 'true'
    if hard:
        db.delete_employee_hard(eid)
    else:
        db.deactivate_employee(eid)
    return jsonify({'ok': True, 'hard': hard})

@app.route('/api/employees/rename', methods=['POST'])
@login_required
def api_rename_employee():
    data = request.get_json(silent=True) or {}
    try:
        return jsonify(db.renomear_funcionario(data.get('de'), data.get('para')))
    except ValueError as e:
        return _err(str(e))
@app.route('/api/employees/funcao', methods=['POST'])
@login_required
def api_funcao_employee():
    """Troca ATENDENTE <-> LIDER da pessoa em todas as unidades dela."""
    data = request.get_json(silent=True) or {}
    nome = (data.get('name') or '').strip()
    try:
        # como estava antes: o Historico mostra "ATENDENTE -> LIDER"
        eram = [e for e in (db.get_employees() or [])
                if (e.get('name') or '').strip().upper() == nome.upper()]
        if eram:
            g._hg_antes = {'name': nome, 'funcao': 'LIDER' if any(
                e.get('funcao') == 'LIDER' for e in eram) else 'ATENDENTE'}
    except Exception:
        pass
    try:
        return jsonify(db.set_funcao_funcionario(nome, data.get('funcao')))
    except ValueError as e:
        return _err(str(e))
@app.route('/api/employees/historico', methods=['GET'])
@login_required
def api_historico_employee():
    """Quantos dias de lancamento a pessoa tem: a tela avisa antes de renomear."""
    nome = (request.args.get('nome') or '').strip()
    return jsonify(db.historico_funcionario(nome))
# ── Webhook: avisa um sistema externo a cada salvamento do Hora a Hora ────────
# Ligado so por ambiente (Easypanel > connecting2 > Environment):
#   WEBHOOK_URL       para onde mandar. Sem ela, nada e enviado.
#   WEBHOOK_SECRET    assina cada envio no cabecalho X-Connecting-Signature.
#   WEBHOOK_DEBOUNCE  segundos entre dois envios da mesma unidade/dia (30).
# O envio roda em segundo plano: quem esta digitando nunca espera o destino.
import hashlib
import hmac
import json as _json
import threading
import time
import urllib.request
_WH_ULTIMO = {}
_WH_TRAVA = threading.Lock()
def _wh_config():
    url = os.environ.get('WEBHOOK_URL', '').strip()
    if not url:
        return None
    try:
        espera = int(os.environ.get('WEBHOOK_DEBOUNCE', '30'))
    except (TypeError, ValueError):
        espera = 30
    return {'url': url,
            'segredo': os.environ.get('WEBHOOK_SECRET', '').strip(),
            'espera': max(0, espera)}
def _wh_retrato(unit, date, leader, rows):
    """O dia inteiro daquela unidade, ja somado — o destino nao precisa
    entender o formato interno do Hora a Hora."""
    por_hora = {}
    por_pessoa = []
    total = 0
    for r in (rows or []):
        if not isinstance(r, dict):
            continue
        nome = str(r.get('name') or '').strip()
        if not nome:
            continue                      # linha em branco nao vira pessoa
        slots = r.get('slots') or {}
        soma = 0
        for s in TIME_SLOTS:
            try:
                v = int(float(slots.get(s['key']) or 0))
            except (TypeError, ValueError):
                continue                  # texto no campo nao quebra o envio
            if v:
                por_hora[s['key']] = por_hora.get(s['key'], 0) + v
                soma += v
        try:
            soma += int(float(r.get('inclusao') or 0))
        except (TypeError, ValueError):
            pass
        por_pessoa.append({'nome': nome,
                           'lider': str(r.get('leader') or leader or ''),
                           'total': soma})
        total += soma
    por_pessoa.sort(key=lambda p: (-p['total'], p['nome']))
    meta_dia = 0
    try:
        for m in (db.get_metas(int(date[0:4]), int(date[5:7])) or []):
            if (m.get('unidade') or '') == unit and not (m.get('bairro') or ''):
                meta_dia = int(float(m.get('meta_dia') or 0))
                break
    except (TypeError, ValueError, KeyError):
        pass
    return {'evento': 'agendamento.salvo',
            'unidade': unit,
            'data': date,
            'lider': leader or '',
            'total_agendamentos': total,
            'por_hora': por_hora,
            'por_pessoa': por_pessoa,
            'meta_dia': meta_dia,
            'falta_para_meta': max(0, meta_dia - total),
            'enviado_em': datetime.utcnow().strftime('%Y-%m-%dT%H:%M:%SZ')}
def _wh_envia(cfg, corpo):
    dados = _json.dumps(corpo, ensure_ascii=False).encode('utf-8')
    cab = {'Content-Type': 'application/json; charset=utf-8',
           'User-Agent': 'connecting-webhook/1'}
    if cfg['segredo']:
        cab['X-Connecting-Signature'] = hmac.new(
            cfg['segredo'].encode('utf-8'), dados, hashlib.sha256).hexdigest()
    pedido = urllib.request.Request(cfg['url'], data=dados, headers=cab,
                                    method='POST')
    try:
        with urllib.request.urlopen(pedido, timeout=8):
            pass
    except Exception as e:
        print('[webhook] falhou:', e, flush=True)
def disparar_webhook(unit, date, leader, rows):
    """Nunca levanta erro: se o webhook falhar, o salvamento ja esta feito."""
    try:
        cfg = _wh_config()
        if not cfg:
            return
        if unit.startswith(LEADS_PREFIX) or unit.startswith(INCL_PREFIX) or unit in (
                ACOMP_UNIT, LEADSAG_UNIT, FECH_UNIT, LEADSHH_UNIT):
            return                        # unidade reservada nao e agendamento
        chave = unit + '|' + date
        agora = time.time()
        with _WH_TRAVA:
            if agora - _WH_ULTIMO.get(chave, 0) < cfg['espera']:
                return                    # a tela salva a cada 1,2s digitando
            _WH_ULTIMO[chave] = agora
        corpo = _wh_retrato(unit, date, leader, rows)
        threading.Thread(target=_wh_envia, args=(cfg, corpo),
                         daemon=True).start()
    except Exception as e:
        print('[webhook] erro ao preparar:', e, flush=True)
# ── API: Agendamentos ─────────────────────────────────────────────────────────
@app.route('/api/appointments', methods=['GET'])
@login_required
def api_appointments():
    date = request.args.get('date')
    year = request.args.get('year')
    month = request.args.get('month')
    unit = request.args.get('unit')
    # LEITURA: vale a lista do Resumo. Sem o parametro "unit" esta rota ja
    # devolve todas as unidades — recusar o recorte de UMA delas so escondia
    # o Ranking por Unidade de quem ve o Resumo inteiro. Nao abre nada novo:
    # e o mesmo dado, so separado por unidade.
    # Gravar continua em /api/appointments/<unit>/<date>, que usa o _units().
    if unit and unit not in _units_resumo():
        return _err(f'Unidade inválida: {unit}')
    if date:
        if not _valid_date(date):
            return _err('Parâmetro "date" inválido. Use YYYY-MM-DD.')
        appts = db.get_appointments_by_date(date)
    elif year and month:
        try:
            y = int(year)
            m = int(month)
            if not (1 <= m <= 12) or not (1900 <= y <= 2999):
                raise ValueError
        except (TypeError, ValueError):
            return _err('Parâmetros "year"/"month" inválidos.')
        appts = db.get_appointments_by_month(y, m)
    else:
        return _err('Informe "date" (YYYY-MM-DD) ou "year"+"month".')
    # Nunca expõe as "unidades" reservadas (Leads e Acompanhamento) nos agendamentos nem no dashboard
    appts = [a for a in appts
             if not a['unit'].startswith(LEADS_PREFIX)
             and not a['unit'].startswith(INCL_PREFIX)
             and a['unit'] != ACOMP_UNIT and a['unit'] != LEADSAG_UNIT
             and a['unit'] != FECH_UNIT and a['unit'] != LEADSHH_UNIT]
    # A tela do sabado se dissolve nas unidades de destino — menos quando e ela
    # mesma que esta sendo pedida, que e o caso da propria tela se lendo.
    # Sem essa excecao, a tela nao conseguiria ler o que ela acabou de salvar.
    if not _eh_agend_dia(unit):
        appts = _redistribui_sabado(appts)
    if unit:
        appts = [a for a in appts if a['unit'] == unit]
    return jsonify(appts)
@app.route('/api/appointments/<unit>/<date>', methods=['GET'])
@login_required
def api_get_appointment(unit, date):
    unit = unquote(unit)
    if not _valid_unit(unit):
        return _err(f'Unidade inválida: {unit}')
    if not _valid_date(date):
        return _err('Data inválida. Use YYYY-MM-DD.')
    appt = db.get_appointment(unit, date)
    return jsonify(appt or {})
@app.route('/api/appointments/<unit>/<date>', methods=['POST'])
@login_required
def api_save_appointment(unit, date):
    unit = unquote(unit)
    if not _valid_unit(unit):
        return _err(f'Unidade inválida: {unit}')
    if not _valid_date(date):
        return _err('Data inválida. Use YYYY-MM-DD.')
    data = request.get_json(silent=True) or {}
    leader = data.get('leader', '')
    rows = data.get('rows', [])
    if not isinstance(leader, str):
        return _err('Campo "leader" deve ser string.')
    if not isinstance(rows, list):
        return _err('Campo "rows" deve ser lista.')
    db.upsert_appointment(unit, date, leader, rows)
    disparar_webhook(unit, date, leader, rows)
    return jsonify({'ok': True})
@app.route('/api/appointments/<unit>/<date>/comparecimento', methods=['POST'])
@login_required
def api_save_comparecimento(unit, date):
    unit = unquote(unit)
    if not _valid_unit(unit):
        return _err(f'Unidade inválida: {unit}')
    if not _valid_date(date):
        return _err('Data inválida. Use YYYY-MM-DD.')
    data = request.get_json(silent=True) or {}
    comp = data.get('comparecimento_data', {})
    if not isinstance(comp, dict):
        return _err('Campo "comparecimento_data" deve ser objeto.')
    db.update_comparecimento(unit, date, comp)
    return jsonify({'ok': True})
@app.route('/api/appointments/<unit>/<date>', methods=['DELETE'])
@login_required
def api_clear_appointment(unit, date):
    unit = unquote(unit)
    if not _valid_unit(unit):
        return _err(f'Unidade inválida: {unit}')
    if not _valid_date(date):
        return _err('Data inválida. Use YYYY-MM-DD.')
    db.clear_appointment(unit, date)
    return jsonify({'ok': True})
# ── API: Leads Recebidos (reusa appointments com unidade reservada por unidade) ──
@app.route('/api/leads/<unit>/<date>', methods=['GET'])
@login_required
def api_get_leads(unit, date):
    unit = unquote(unit)
    if not _valid_unit(unit):
        return _err(f'Unidade inválida: {unit}')
    if not _valid_date(date):
        return _err('Data inválida. Use YYYY-MM-DD.')
    # Le das tabelas organizadas. Se o dia nao estiver la, cai no JSON.
    linhas = db.get_leads_dia(LEADS_PREFIX + unit, date)
    if linhas:
        return jsonify({'unit': LEADS_PREFIX + unit, 'date': date, 'leader': '',
                        'rows': linhas, 'comparecimento_data': {}})
    appt = db.get_appointment(LEADS_PREFIX + unit, date)
    return jsonify(appt or {})
@app.route('/api/leads/<unit>/<date>', methods=['POST'])
@login_required
def api_save_leads(unit, date):
    unit = unquote(unit)
    if not _valid_unit(unit):
        return _err(f'Unidade inválida: {unit}')
    if not _valid_date(date):
        return _err('Data inválida. Use YYYY-MM-DD.')
    data = request.get_json(silent=True) or {}
    leader = data.get('leader', '')
    rows = data.get('rows', [])
    if not isinstance(leader, str):
        return _err('Campo "leader" deve ser string.')
    if not isinstance(rows, list):
        return _err('Campo "rows" deve ser lista.')
    db.upsert_appointment(LEADS_PREFIX + unit, date, leader, rows)
    return jsonify({'ok': True})
@app.route('/api/leads/<unit>/<date>', methods=['DELETE'])
@login_required
def api_clear_leads(unit, date):
    unit = unquote(unit)
    if not _valid_unit(unit):
        return _err(f'Unidade inválida: {unit}')
    if not _valid_date(date):
        return _err('Data inválida. Use YYYY-MM-DD.')
    db.clear_appointment(LEADS_PREFIX + unit, date)
    return jsonify({'ok': True})
# ── API: Constantes ───────────────────────────────────────────────────────────
# Carimbo da versao publicada. Sai da data dos arquivos, e nao do momento em que
# o processo subiu: assim os dois workers do Gunicorn devolvem o MESMO valor.
# Se fosse a hora de inicio, cada worker teria o seu e a tela ficaria
# recarregando em looping, alternando entre os dois.
def _versao_app():
    base = os.path.dirname(os.path.abspath(__file__))
    alvos = [os.path.abspath(__file__),
             os.path.join(base, 'templates', 'dashboard.html'),
             os.path.join(base, 'templates', 'base.html'),
             os.path.join(base, 'static', 'style.css')]
    marcas = []
    for p in alvos:
        try:
            marcas.append(int(os.path.getmtime(p)))
        except OSError:
            pass
    return str(max(marcas)) if marcas else '0'

VERSAO_APP = _versao_app()
# ── Resumo de Agendamentos do dia (Hora a Hora) ─────────────────────────────
# Rota enxuta: devolve so nome e total de cada TMK, por unidade. Feita para a
# tela do Resumo Geral se atualizar sozinha sem rebaixar o dashboard inteiro.
# ── Leads HxH dentro do cartao "Agendamentos do dia" ───────────────────────
# O LOCAL do Leads HxH casa com a unidade pelo nome, sem acento. So entra aqui
# quem tem nome diferente da unidade: o local BELEM e a unidade PARA.
LEADSHH_LOCAL_UNIDADE = {'BELEM': 'PARA'}


def _leadshh_chave(nome):
    k = _sem_acento(nome)
    k = LEADSHH_LOCAL_UNIDADE.get(k, k)
    return k.replace('SAO LUIZ', 'SAO LUIS')


def _leadshh_por_local(date=None, ano=None, mes=None):
    """Leads do Leads HxH somados por unidade: {chave: total} do dia (date)
    ou do mes (ano + mes). Nunca levanta erro: sem leitura, volta vazio e o
    cartao mostra "—"."""
    try:
        if date:
            linhas = db.get_leads_dia(LEADSHH_UNIT, date)
            if not linhas:
                linhas = (db.get_appointment(LEADSHH_UNIT, date) or {}).get('rows') or []
        else:
            dias = db.get_leads_mes(LEADSHH_UNIT, ano, mes)
            if dias is None:
                dias = [a for a in (db.get_appointments_by_month(ano, mes) or [])
                        if a.get('unit') == LEADSHH_UNIT]
            linhas = [l for d in (dias or []) for l in (d.get('rows') or [])]
    except Exception:
        return {}
    out = {}
    for l in (linhas if isinstance(linhas, list) else []):
        if not isinstance(l, dict):
            continue
        k = _leadshh_chave(l.get('local'))
        if not k:
            continue
        slots = l.get('slots') or {}
        n = 0
        for s in TIME_SLOTS:
            try:
                n += int(float(slots.get(s['key']) or 0))
            except (TypeError, ValueError):
                pass
        out[k] = out.get(k, 0) + n
    return out
@app.route('/api/agendamentos_dia', methods=['GET'])
@login_required
def api_agendamentos_dia():
    """Resumo do Hora a Hora por unidade e pessoa.

    Com "date" devolve o dia; com "ano"+"mes" devolve o mes inteiro somado
    por pessoa. O Resumo Geral chama um ou outro conforme o filtro do topo.
    A meta do dia e a do mes vao nas duas respostas — quem escolhe qual usar
    e a tela, porque e ela que sabe o que esta mostrando.
    """
    date = request.args.get('date')
    if date:
        if not _valid_date(date):
            return _err('Data invalida. Use YYYY-MM-DD.')
        registros = db.get_appointments_by_date(date)
        ano, mes  = int(date[0:4]), int(date[5:7])
        periodo   = 'dia'
    else:
        try:
            ano = int(request.args.get('ano'))
            mes = int(request.args.get('mes') or 0)    # sem "mes" = o ano inteiro
        except (TypeError, ValueError):
            return _err('Informe "date" (YYYY-MM-DD) ou "ano"+"mes".')
        if not (0 <= mes <= 12) or not (1900 <= ano <= 2999):
            return _err('Ano ou mes fora do intervalo.')
        if mes:
            registros = db.get_appointments_by_month(ano, mes)
            periodo   = 'mes'
        else:
            registros = db.get_appointments_by_year(ano)
            periodo   = 'ano'
        date      = ''

    # O sabado entra ja dentro da unidade de destino, antes de qualquer soma.
    registros = _redistribui_sabado(registros)

    # E some da lista de cartoes: ele nao e uma unidade, e um jeito de lancar.
    _dias = _dias_agend()
    validas = [u for u in _units_resumo() if not _eh_agend_dia(u, _dias)]
    conj = set(validas)
    por_unidade = {u: {} for u in validas}

    for a in (registros or []):
        unit = a.get('unit') or ''
        if unit not in conj:
            continue
        alvo = por_unidade[unit]
        for r in (a.get('rows') or []):
            if not isinstance(r, dict):
                continue
            nome = (r.get('name') or '').strip()
            if not nome:
                continue
            slots = r.get('slots') or {}
            tot = 0
            for s in TIME_SLOTS:
                try:
                    tot += int(float(slots.get(s['key']) or 0))
                except (TypeError, ValueError):
                    pass
            try:
                tot += int(float(r.get('inclusao') or 0))
            except (TypeError, ValueError):
                pass
            alvo[nome] = alvo.get(nome, 0) + tot

    # Meta de agendamentos do dia, por unidade (campo META AGEND DIA).
    # Linhas de bairro nao entram: a caixa e da unidade inteira.
    meta_de = {}
    meta_mes_de = {}
    try:
        # no ano inteiro, a meta de cada unidade e a soma das metas dos 12 meses
        for mm in ([mes] if mes else range(1, 13)):
            for m in (db.get_metas(ano, mm) or []):
                if not (m.get('bairro') or ''):
                    u = m.get('unidade') or ''
                    if mes:
                        try:
                            meta_de[u] = int(float(m.get('meta_dia') or 0))
                        except (TypeError, ValueError):
                            pass
                    try:
                        meta_mes_de[u] = meta_mes_de.get(u, 0) + int(float(m.get('meta_agend') or 0))
                    except (TypeError, ValueError):
                        pass
    except Exception:
        pass

    # Marcas do modo TV, uma leitura so. Unidade sem registro (ou com a coluna
    # recem-criada) vale como ligada nas duas — o painel so muda depois que
    # alguem desmarcar alguma coisa no cadastro.
    try:
        _tv = {u['nome']: (bool(u.get('tv_mostrar', True)),
                           bool(u.get('tv_somar', True)))
               for u in (db.get_unidades() or [])}
    except Exception:
        _tv = {}

    # leads do Leads HxH no mesmo periodo; unidade sem local fica com None
    if periodo == 'ano':
        leads_de = {}
        for mm in range(1, 13):
            for k, v in _leadshh_por_local(None, ano, mm).items():
                leads_de[k] = leads_de.get(k, 0) + v
    else:
        leads_de = _leadshh_por_local(date or None, ano, mes)
    out = []
    for u in validas:
        pessoas = [{'nome': n, 'ags': v} for n, v in por_unidade[u].items()]
        pessoas.sort(key=lambda p: (-p['ags'], p['nome']))
        marcas = _tv.get(u, (True, True))
        out.append({
            'unidade': u,
            'total': sum(p['ags'] for p in pessoas),
            'meta_dia': meta_de.get(u, 0),
            'meta_mes': meta_mes_de.get(u, 0),
            'tv_mostrar': marcas[0],
            'tv_somar': marcas[1],
            'leads': leads_de.get(_leadshh_chave(u)),
            'pessoas': pessoas,
        })

    return jsonify({'date': date, 'periodo': periodo, 'ano': ano, 'mes': mes,
                    'v': VERSAO_APP, 'unidades': out})
@app.route('/api/periodos_com_dados', methods=['GET'])
@login_required
def api_periodos_com_dados():
    """Anos, meses e dias que tem lancamento: so eles aparecem nos seletores
    Data, Mes e Ano do Resumo Geral."""
    return jsonify(db.periodos_com_dados())
@app.route('/api/constants')
@login_required
def api_constants():
    # units        -> onde ela pode ENTRAR: barra lateral, Funcionarios, Metas
    # units_resumo -> o que o Resumo Geral desenha. So o painel usa.
    # O sabado continua na barra lateral (units) — e preciso poder entrar nele.
    # Mas ele nao e um cartao do painel (units_resumo): os numeros dele ja vao
    # aparecer dentro de PARA, MANAUS e companhia.
    _dias = _dias_agend()
    return jsonify({'units': _units(),
                    # units_telas -> o que as telas de relatorio enxergam: tudo
                    'units_telas': _todas_unidades(),
                    'units_resumo': [u for u in _units_resumo()
                                     if not _eh_agend_dia(u, _dias)],
                    'months': MONTHS, 'time_slots': TIME_SLOTS})
# Chaves de leads que entraram — montadas a partir das fontes cadastradas.
# A fonte ANTIGOS continua sendo lançada e exibida, mas NÃO soma no total de leads.
FONTES_FORA_DO_TOTAL = {'antigos'}
LEAD_KEYS_FALLBACK = ['wbp_lead', 'vbot_lead', 'mkt_lead', 'whats_lead', 'mabe_lead']
def _lead_keys():
    """Chaves que somam no total de leads recebidos."""
    try:
        chaves = [f"{f['chave']}_lead" for f in db.get_fontes()
                  if f['chave'] not in FONTES_FORA_DO_TOTAL]
        return chaves or LEAD_KEYS_FALLBACK
    except Exception:
        return LEAD_KEYS_FALLBACK
@app.route('/api/leads_totais', methods=['GET'])
@login_required
def api_leads_totais():
    """Retorna o total de leads recebidos por unidade (dia ou mês).
    Usado no Resumo Geral para mostrar Leads -> Agendamentos -> Comparecimentos -> %."""
    date = request.args.get('date')
    year = request.args.get('year')
    month = request.args.get('month')
    if date:
        if not _valid_date(date):
            return _err('Parâmetro "date" inválido. Use YYYY-MM-DD.')
        appts = db.get_leads_data(LEADS_PREFIX, date)
        if appts is None:
            appts = db.get_appointments_by_date(date)
    elif year and month:
        try:
            y = int(year)
            m = int(month)
            if not (1 <= m <= 12) or not (1900 <= y <= 2999):
                raise ValueError
        except (TypeError, ValueError):
            return _err('Parâmetros "year"/"month" inválidos.')
        appts = db.get_leads_mes(LEADS_PREFIX, y, m)
        if appts is None:
            appts = db.get_appointments_by_month(y, m)
    else:
        return _err('Informe "date" (YYYY-MM-DD) ou "year"+"month".')
    # Soma os leads so das unidades reservadas LEADS::, por unidade real
    totais = {u: 0 for u in _units_resumo()}
    lead_keys = _lead_keys()
    for a in appts:
        unit = a['unit']
        if not unit.startswith(LEADS_PREFIX):
            continue
        unidade_real = unit[len(LEADS_PREFIX):]
        if unidade_real not in totais:
            continue
        for r in (a.get('rows') or []):
            lead_data = r.get('lead') or {}
            totais[unidade_real] += sum(int(lead_data.get(k) or 0) for k in lead_keys)
    return jsonify(totais)
@app.route('/api/leads_por_tmk', methods=['GET'])
@login_required
def api_leads_por_tmk():
    """Retorna o total de leads recebidos por TMK (nome), somando todas as unidades.
    Usado no Ranking de TMK do painel Extrair Dados."""
    date = request.args.get('date')
    year = request.args.get('year')
    month = request.args.get('month')
    if date:
        if not _valid_date(date):
            return _err('Parâmetro "date" inválido. Use YYYY-MM-DD.')
        appts = db.get_leads_data(LEADS_PREFIX, date)
        if appts is None:
            appts = db.get_appointments_by_date(date)
    elif year and month:
        try:
            y = int(year)
            m = int(month)
            if not (1 <= m <= 12) or not (1900 <= y <= 2999):
                raise ValueError
        except (TypeError, ValueError):
            return _err('Parâmetros "year"/"month" inválidos.')
        appts = db.get_leads_mes(LEADS_PREFIX, y, m)
        if appts is None:
            appts = db.get_appointments_by_month(y, m)
    else:
        return _err('Informe "date" (YYYY-MM-DD) ou "year"+"month".')
    # Soma os leads por nome de TMK (apenas das "unidades" reservadas LEADS::)
    por_tmk = {}
    lead_keys = _lead_keys()
    for a in appts:
        unit = a['unit']
        if not unit.startswith(LEADS_PREFIX):
            continue
        for r in (a.get('rows') or []):
            nome = (r.get('name') or '').strip()
            if not nome:
                continue
            lead_data = r.get('lead') or {}
            total = sum(int(lead_data.get(k) or 0) for k in lead_keys)
            por_tmk[nome] = por_tmk.get(nome, 0) + total
    return jsonify(por_tmk)
def _role_allowed(*roles):
    user_role = session.get('role', 'all')
    # 'visual' entra em todas as areas — ele so nao escreve, e quem impede
    # isso e o _guarda_somente_visualizacao, nao esta funcao.
    if user_role in ('all', 'admin', 'ambos', PAPEL_VISUAL):
        return True
    # Personalizado entra na Confirmacao se tiver ao menos uma atendente
    # marcada ou a Analise Geral. QUAL aba ela abre quem decide e o
    # _guarda_personalizado; aqui so dizemos que a area nao e proibida.
    if user_role == 'personalizado' and 'confirmacao' in roles:
        p = _perm_sessao()
        return bool(p.get('atendentes') or p.get('conf_geral'))
    return user_role in roles
ATENDENTES_FALLBACK = ['VIVIANE', 'DIELLEM', 'LIVYA', 'KEILANE', 'LUANE', 'MARIA']
def _atendentes():
    """Atendentes que ESTA pessoa pode ver.

    Mesma ideia do _units(): sem sessao ou fora do papel 'personalizado',
    devolve a equipe inteira — o comportamento de sempre.
    """
    try:
        todas = [a['nome'] for a in db.get_atendentes()] or ATENDENTES_FALLBACK
    except Exception:
        todas = ATENDENTES_FALLBACK
    try:
        if session.get('role') != 'personalizado':
            return todas
        livres = {str(x).strip().upper()
                  for x in (_perm_sessao().get('atendentes') or [])}
        return [a for a in todas if a.strip().upper() in livres]
    except Exception:
        return todas
UNIDADES_CONF = {
    'MANAUS': ['MANAUS'],
    'MANOA': ['MANOA'],
    'PARÁ': ['ANANINDEUA','AUGUSTO MONTENEGRO','BRAGANÇA','CAPANEMA',
              'CAPITAO POÇO','CASTANHAL','CIDADE NOVA','JOSÉ BONIFÁCIO',
              'JURUNAS','MARABÁ','MARAMBAIA','SANTAREM','TELEGRAFO'],
    'FORTALEZA': ['FORTALEZA'],
    'SÃO LUIZ': ['SÃO LUIZ'],
}
def _norm_atendente(value):
    """Valida e normaliza o nome da atendente vindo da query string.
    Retorna o nome em maiúsculo se for válido, ou None caso contrário."""
    if not value:
        return None
    v = value.strip().upper()
    return v if v in _atendentes() else None
@app.route('/confirmacao')
@login_required
def confirmacao_analise():
    if not _role_allowed('confirmacao'):
        return redirect(url_for('dashboard'))
    return render_template('analise_confirmacao.html',
                           atendentes=_atendentes(),
                           unidades_conf=UNIDADES_CONF,
                           atendente=None)
@app.route('/confirmacao/<atendente>')
@login_required
def confirmacao_page(atendente=None):
    if not _role_allowed('confirmacao'):
        return redirect(url_for('dashboard'))
    if atendente:
        atendente = atendente.upper()
        if atendente not in _atendentes():
            return redirect(url_for('confirmacao_analise'))
    return render_template('confirmacao.html', atendente=atendente, atendentes=_atendentes(),
                           pode_punir=_ve_mais_punicao())
@app.route('/api/confirmacoes', methods=['GET'])
@login_required
def api_list_confirmacoes():
    if not _role_allowed('confirmacao'):
        return _err('Sem permissão.', 403)
    mes       = request.args.get('mes')
    data_str  = request.args.get('data_str')
    tmk       = request.args.get('tmk')
    atendente = _norm_atendente(request.args.get('atendente'))
    # Validação server-side do TMK
    if tmk:
        if not isinstance(tmk, str):
            return _err('tmk deve ser uma string.')
        if len(tmk) > 200:
            return _err('tmk muito longo (máximo 200 caracteres).')
    return jsonify(db.get_confirmacoes(mes=mes, data_str=data_str, tmk=tmk, atendente=atendente))
@app.route('/api/confirmacoes/versao', methods=['GET'])
@login_required
def api_versao_confirmacoes():
    """So a impressao digital do dia (quantas linhas + um resumo). A tela da
    Confirmacao pergunta isto a cada 2 segundos e so baixa a lista inteira
    quando muda — e o que deixa a tela em tempo real sem pesar."""
    if not _role_allowed('confirmacao'):
        return _err('Sem permissão.', 403)
    data_str = (request.args.get('data_str') or '').strip()
    if not data_str:
        return _err('Informe data_str.')
    atendente = _norm_atendente(request.args.get('atendente'))
    return jsonify(db.versao_confirmacoes(data_str, atendente))
@app.route('/api/confirmacoes/clear_day', methods=['DELETE'])
@login_required
def api_clear_day_confirmacoes():
    if not _role_allowed('confirmacao'):
        return _err('Sem permissão.', 403)
    data_str  = request.args.get('data_str')
    atendente = _norm_atendente(request.args.get('atendente'))
    if not data_str:
        return _err('Informe data_str.')
    db.clear_confirmacoes_dia(data_str, atendente=atendente)
    return jsonify({'ok': True})
@app.route('/api/confirmacoes', methods=['POST'])
@login_required
def api_create_confirmacao():
    if not _role_allowed('confirmacao'):
        return _err('Sem permissão.', 403)
    data = request.get_json(silent=True) or {}
    # Normaliza o atendente se vier informado
    at = _norm_atendente(data.get('atendente'))
    if at:
        data['atendente'] = at
    cid = db.create_confirmacao(data)
    return jsonify({'id': cid}), 201
@app.route('/api/confirmacoes/<int:cid>', methods=['PUT'])
@login_required
def api_update_confirmacao(cid):
    if not _role_allowed('confirmacao'):
        return _err('Sem permissão.', 403)
    data = request.get_json(silent=True) or {}
    db.update_confirmacao(cid, data)
    return jsonify({'ok': True})
@app.route('/api/confirmacoes/<int:cid>', methods=['DELETE'])
@login_required
def api_delete_confirmacao(cid):
    if not _role_allowed('confirmacao'):
        return _err('Sem permissão.', 403)
    db.delete_confirmacao(cid)
    return jsonify({'ok': True})
@app.route('/api/confirmacoes/bulk', methods=['POST'])
@login_required
def api_bulk_confirmacoes():
    if not _role_allowed('confirmacao'):
        return _err('Sem permissão.', 403)
    data = request.get_json(silent=True) or {}
    rows = data.get('rows', [])
    if not isinstance(rows, list):
        return _err('rows deve ser uma lista.')
    # Atendente do lote: aplica a mesma etiqueta a todas as linhas coladas.
    at = _norm_atendente(data.get('atendente'))
    if at:
        for r in rows:
            if isinstance(r, dict):
                r['atendente'] = at
    db.bulk_insert_confirmacoes(rows)
    return jsonify({'ok': True, 'count': len(rows)}), 201
@app.route('/api/confirmacoes/cores', methods=['POST'])
@login_required
def api_cores_confirmacoes():
    """Pinta (ou tira a cor de) varias caixas de uma vez, igual ao balde do Excel.
    So mexe na cor: nenhum dado da confirmacao muda."""
    if not _role_allowed('confirmacao'):
        return _err('Sem permissão.', 403)
    data = request.get_json(silent=True) or {}
    grupos = data.get('grupos')
    if not isinstance(grupos, list) or not grupos:
        return _err('Informe as caixas.')
    if len(grupos) > 300:
        return _err('Seleção grande demais.')
    total = sum(len(g['ids']) for g in grupos
                if isinstance(g, dict) and isinstance(g.get('ids'), list))
    if total > 60000:
        return _err('Seleção grande demais.')
    try:
        n = db.pinta_confirmacoes(grupos)
    except ValueError as e:
        return _err(str(e))
    return jsonify({'ok': True, 'linhas': n})
@app.route('/api/confirmacoes/ordem', methods=['POST'])
@login_required
def api_ordem_confirmacoes():
    """Grava a ordem das linhas do dia depois de arrastar uma linha na tela."""
    if not _role_allowed('confirmacao'):
        return _err('Sem permissão.', 403)
    data = request.get_json(silent=True) or {}
    ids = data.get('ids')
    if not isinstance(ids, list) or not ids:
        return _err('Informe a lista de ids.')
    if len(ids) > 3000:
        return _err('Lista grande demais.')
    try:
        ids = [int(x) for x in ids]
    except (TypeError, ValueError):
        return _err('ids inválidos.')
    db.reordenar_confirmacoes(ids)
    return jsonify({'ok': True})
# ── Inclusões da Confirmação ────────────────────────────────────────────────
# Cliente que a atendente lanca na mao: NAO veio da planilha e NAO entra na
# tabela de confirmacoes. Mora na unidade reservada INCL::<ATENDENTE>, no mesmo
# esquema do Acompanhamento e do Fechamento — reusa a tabela de appointments,
# entao nao precisa de tabela nova nem de migracao.
#
# Cada linha e {'nome','numero','unidade','horario'}. 'nome', e nao 'name', de
# proposito: 'name' e a chave que as somas do Hora a Hora procuram. Se um dia
# este registro escapar de algum filtro, soma zero em vez de sujar o numero de
# alguem.
INCL_PREFIX = "INCL::"


def _incl_unit(atendente):
    """A unidade reservada desta atendente. None se o nome nao for da equipe."""
    nome = str(atendente or '').strip().upper()
    if nome not in _atendentes():
        return None
    return INCL_PREFIX + nome


@app.route('/api/inclusoes/<date>', methods=['GET'])
@login_required
def api_get_inclusoes(date):
    if not _role_allowed('confirmacao'):
        return _err('Sem permissão.', 403)
    if not _valid_date(date):
        return _err('Data inválida. Use YYYY-MM-DD.')
    unidade = _incl_unit(request.args.get('atendente'))
    if not unidade:
        return _err('Informe uma atendente da equipe.')
    # Le da tabela organizada 'inclusoes'. Se ela nao responder, ou vier vazia,
    # cai no jeito antigo: o JSON do appointments.
    linhas = db.get_inclusoes_dia(unidade[len(INCL_PREFIX):], date)
    if not linhas:
        linhas = (db.get_appointment(unidade, date) or {}).get('rows') or []
    return jsonify(linhas if isinstance(linhas, list) else [])


@app.route('/api/inclusoes/<date>', methods=['POST'])
@login_required
def api_save_inclusoes(date):
    """Grava a lista inteira do dia.

    E assim que apagar funciona: a tela manda a lista sem a linha. Uma rota
    so, em vez de criar e apagar separados, e menos coisa para sair de
    sincronia — e a caixa e de um dia, nunca e uma lista grande.
    """
    if not _role_allowed('confirmacao'):
        return _err('Sem permissão.', 403)
    if not _valid_date(date):
        return _err('Data inválida. Use YYYY-MM-DD.')
    dados = request.get_json(silent=True) or {}
    unidade = _incl_unit(dados.get('atendente'))
    if not unidade:
        return _err('Informe uma atendente da equipe.')
    linhas = dados.get('rows')
    if not isinstance(linhas, list):
        return _err('Campo "rows" deve ser lista.')
    limpas = []
    for r in linhas[:300]:          # teto: a caixa e de um dia, nao de um ano
        if not isinstance(r, dict):
            continue
        nome = str(r.get('nome') or '').strip()
        if not nome:
            continue                # linha sem nome nao e inclusao
        limpas.append({'nome':    nome[:120],
                       'numero':  str(r.get('numero') or '').strip()[:40],
                       'unidade': str(r.get('unidade') or '').strip()[:60],
                       'horario': str(r.get('horario') or '').strip()[:20]})
    db.upsert_appointment(unidade, date, '', limpas)
    return jsonify({'ok': True, 'count': len(limpas)})


@app.route('/api/inclusoes_rank', methods=['GET'])
@login_required
def api_inclusoes_rank():
    """Quantas inclusoes cada atendente fez, dia a dia, no mes pedido.

    Devolve o detalhe por DATA, e nao o total ja somado: a Analise Geral tem
    tres periodos (dia, semana e mes) e a semana atravessa dois meses. Somar
    aqui obrigaria a tela a pedir de um jeito diferente para cada periodo;
    assim ela pede o mes e soma o recorte que esta mostrando.

    Uma leitura do banco por mes — nao uma por atendente.
    """
    if not _role_allowed('confirmacao'):
        return _err('Sem permissão.', 403)
    try:
        ano = int(request.args.get('ano'))
        mes = int(request.args.get('mes'))
    except (TypeError, ValueError):
        return _err('Informe "ano" e "mes".')
    if not (1 <= mes <= 12) or not (1900 <= ano <= 2999):
        return _err('Ano ou mes fora do intervalo.')
    livres = {str(a).strip().upper() for a in _atendentes()}
    # Le da tabela organizada 'inclusoes'. None = nao deu: segue pelo JSON abaixo.
    lidas = db.get_inclusoes_mes(ano, mes)
    if lidas is not None:
        return jsonify([x for x in lidas
                        if str(x['atendente']).strip().upper() in livres])
    saida = []
    for a in (db.get_appointments_by_month(ano, mes) or []):
        unit = a.get('unit') or ''
        if not unit.startswith(INCL_PREFIX):
            continue
        nome = unit[len(INCL_PREFIX):]
        if nome.strip().upper() not in livres:
            continue          # atendente fora do cadastro nao entra no rank
        por_uni = {}
        for r in (a.get('rows') or []):
            if isinstance(r, dict) and str(r.get('nome') or '').strip():
                u = str(r.get('unidade') or '').strip().upper()
                por_uni[u] = por_uni.get(u, 0) + 1
        for u, n in por_uni.items():
            saida.append({'atendente': nome, 'data': a.get('date') or '',
                          'unidade': u, 'total': n})
    return jsonify(saida)
# ── API: Metas ────────────────────────────────────────────────────────────────
@app.route('/api/metas', methods=['GET'])
@login_required
def api_get_metas():
    try:
        ano = int(request.args.get('ano'))
        mes = int(request.args.get('mes'))
    except (TypeError, ValueError):
        return _err('Informe ano e mes válidos.')
    if not (1 <= mes <= 12) or not (1900 <= ano <= 2999):
        return _err('Ano ou mês fora do intervalo.')
    return jsonify(db.get_metas(ano, mes))
@app.route('/api/metas', methods=['POST'])
@login_required
def api_save_metas():
    data = request.get_json(silent=True) or {}
    try:
        ano = int(data.get('ano'))
        mes = int(data.get('mes'))
    except (TypeError, ValueError):
        return _err('Informe ano e mes válidos.')
    if not (1 <= mes <= 12) or not (1900 <= ano <= 2999):
        return _err('Ano ou mês fora do intervalo.')
    metas = data.get('metas', [])
    if not isinstance(metas, list):
        return _err('metas deve ser uma lista.')
    # Valida unidades
    for m in metas:
        u = m.get('unidade')
        if u not in _units():
            return _err(f'Unidade inválida nas metas: {u}')
    db.bulk_upsert_metas(ano, mes, metas)
    return jsonify({'ok': True, 'count': len(metas)})

# ── Fontes de leads (Configuração) ───────────────────────────────────────────
@app.route('/configuracao/fontes')
@admin_required
def fontes_page():
    return render_template('fontes.html')
@app.route('/api/fontes', methods=['GET'])
@login_required
def api_list_fontes():
    return jsonify(db.get_fontes())
@app.route('/api/fontes', methods=['POST'])
@admin_required
def api_create_fonte():
    data = request.get_json(silent=True) or {}
    try:
        return jsonify(db.create_fonte(data.get('nome'), data.get('chave'))), 201
    except ValueError as e:
        return _err(str(e))
@app.route('/api/fontes/<int:fid>', methods=['DELETE'])
@admin_required
def api_delete_fonte(fid):
    db.delete_fonte(fid)
    return jsonify({'ok': True})
# ── Unidades (Configuração) ──────────────────────────────────────────────────
@app.route('/configuracao/usuarios')
@admin_required
def usuarios_conf_page():
    """A MESMA tela de Usuarios, com a barra lateral da Confirmacao.

    O template e o mesmo arquivo: so a moldura muda. Duas copias de
    users.html seria o caminho curto hoje e a divergencia de amanha —
    toda correcao teria de ser feita duas vezes, e um dia nao seria.
    """
    return render_template('users.html',
                           base_tpl='base_confirmacao.html',
                           atendentes=_atendentes())
@app.route('/configuracao/unidades')
@admin_required
def unidades_page():
    return render_template('unidades.html')
@app.route('/api/unidades', methods=['GET'])
@login_required
def api_list_unidades():
    # so leitura da lista: nao abre o Hora a Hora de ninguem
    livres = set(_todas_unidades())
    return jsonify([u for u in db.get_unidades() if u.get('nome') in livres])
@app.route('/api/unidades', methods=['POST'])
@admin_required
def api_create_unidade():
    data = request.get_json(silent=True) or {}
    try:
        return jsonify(db.create_unidade(
            data.get('nome'), data.get('regiao'), data.get('agend_dia'),
            data.get('tv_mostrar', True), data.get('tv_somar', True))), 201
    except ValueError as e:
        return _err(str(e))


@app.route('/api/unidades/<int:uid>/tv', methods=['POST'])
@admin_required
def api_set_tv(uid):
    """Liga/desliga a unidade no modo TV do cartao "Agendamentos do dia".

    As duas marcas sao independentes de proposito: da para somar sem aparecer
    (um numero que entra na conta mas nao ocupa espaco na parede) e aparecer
    sem somar (a AÇÃO, que e para acompanhar mas nao entra no total).
    """
    data = request.get_json(silent=True) or {}
    try:
        return jsonify(db.set_tv_unidade(uid, data.get('tv_mostrar'),
                                         data.get('tv_somar')))
    except ValueError as e:
        return _err(str(e))
@app.route('/api/unidades/<int:uid>/agend_dia', methods=['POST'])
@admin_required
def api_set_agend_dia(uid):
    """Liga ou desliga o "agendamento para um dia" de uma unidade ja criada."""
    data = request.get_json(silent=True) or {}
    try:
        return jsonify(db.set_agend_dia_unidade(uid, data.get('agend_dia')))
    except ValueError as e:
        return _err(str(e))
@app.route('/api/unidades/<int:uid>/regiao', methods=['POST'])
@admin_required
def api_set_regiao(uid):
    data = request.get_json(silent=True) or {}
    try:
        return jsonify(db.set_regiao_unidade(uid, data.get('regiao')))
    except ValueError as e:
        return _err(str(e))
@app.route('/api/unidades/<int:uid>/nome', methods=['POST'])
@admin_required
def api_rename_unidade(uid):
    data = request.get_json(silent=True) or {}
    try:
        return jsonify(db.renomear_unidade(uid, data.get('nome')))
    except ValueError as e:
        return _err(str(e))
@app.route('/api/unidades/ordem', methods=['POST'])
@admin_required
def api_ordem_unidades():
    data = request.get_json(silent=True) or {}
    ids = data.get('ids') or []
    if not isinstance(ids, list) or not ids:
        return _err('Lista de unidades vazia.')
    try:
        return jsonify(db.reordenar_unidades(ids))
    except ValueError as e:
        return _err(str(e))
@app.route('/api/regioes', methods=['GET'])
@login_required
def api_list_regioes():
    return jsonify(db.get_regioes())
@app.route('/api/unidades/<int:uid>', methods=['DELETE'])
@admin_required
def api_delete_unidade(uid):
    alvo = next((u for u in db.get_unidades() if u['id'] == uid), None)
    if not alvo:
        return _err('Unidade não encontrada.', 404)
    n = db.count_appointments_unidade(alvo['nome'])
    if n > 0:
        return _err(f"Não dá para remover: a unidade '{alvo['nome']}' tem {n} dia(s) com dados lançados.", 409)
    db.delete_unidade(uid)
    return jsonify({'ok': True})
# ── Conexoes (Configuracao) ──────────────────────────────────────────────────
@app.route('/configuracao/conexoes')
@admin_required
def conexoes_page():
    return render_template('conexoes.html')

@app.route('/api/conexoes/status', methods=['GET'])
@admin_required
def api_conexoes_status():
    """Diz o que esta configurado, SEM devolver chave nem segredo.
    Da URL do webhook so mostramos host e caminho, nunca query string."""
    url = os.environ.get('WEBHOOK_URL', '').strip()
    visivel = ''
    if url:
        try:
            from urllib.parse import urlsplit
            p = urlsplit(url)
            visivel = (p.scheme + '://' + p.netloc + p.path) if p.netloc else '(definida)'
        except Exception:
            visivel = '(definida)'
    try:
        debounce = int(os.environ.get('WEBHOOK_DEBOUNCE', '30'))
    except ValueError:
        debounce = 30
    return jsonify({
        'api_key':          bool(os.environ.get('EXTERNAL_API_KEY', '').strip()),
        'webhook_url':      visivel,
        'webhook_secret':   bool(os.environ.get('WEBHOOK_SECRET', '').strip()),
        'webhook_debounce': debounce,
    })
# ── Bairros das unidades (Configuração) ──────────────────────────────────────
@app.route('/api/bairros', methods=['GET'])
@login_required
def api_list_bairros():
    unidade = request.args.get('unidade')
    if unidade:
        unidade = unquote(unidade)
        if unidade not in _todas_unidades():
            return _err(f'Unidade inválida: {unidade}')
    return jsonify(db.get_bairros(unidade))
@app.route('/api/bairros/mapa', methods=['GET'])
@login_required
def api_bairros_mapa():
    """{'PARÁ': ['Augusto', ...], ...} — usado pelo Comparecimento e pelas Metas."""
    return jsonify(db.get_bairros_por_unidade())
@app.route('/api/bairros', methods=['POST'])
@admin_required
def api_create_bairro():
    data = request.get_json(silent=True) or {}
    unidade = (data.get('unidade') or '').strip()
    if not _valid_unit(unidade):
        return _err(f'Unidade inválida: {unidade}')
    try:
        return jsonify(db.create_bairro(unidade, data.get('nome'))), 201
    except ValueError as e:
        return _err(str(e))
@app.route('/api/bairros/<int:bid>', methods=['DELETE'])
@admin_required
def api_delete_bairro(bid):
    db.delete_bairro(bid)
    return jsonify({'ok': True})
# ── Acompanhamento Unidades ──────────────────────────────────────────────────
# ── Faltas e Advertencias ────────────────────────────────────────────────────
@app.route('/faltas')
@login_required
def faltas_page():
    return render_template('faltas.html')


@app.route('/api/flags', methods=['GET'])
@login_required
def api_flags():
    return jsonify(db.get_flags())


@app.route('/api/flags', methods=['POST'])
@login_required
def api_cria_flag():
    d = request.get_json(silent=True) or {}
    try:
        return jsonify(db.create_flag(d.get('nome'), d.get('bg'), d.get('fg'),
                                      d.get('icone', ''), d.get('tipo', ''))), 201
    except ValueError as e:
        return _err(str(e))


@app.route('/api/flags/<int:fid>', methods=['POST'])
@login_required
def api_edita_flag(fid):
    d = request.get_json(silent=True) or {}
    try:
        return jsonify(db.update_flag(fid, d))
    except ValueError as e:
        return _err(str(e))


@app.route('/api/flags/<int:fid>', methods=['DELETE'])
@login_required
def api_apaga_flag(fid):
    usados = db.count_ocorrencias_flag(fid)
    db.delete_flag(fid)
    return jsonify({'ok': True, 'registros_afetados': usados})


@app.route('/api/ocorrencias', methods=['GET'])
@login_required
def api_ocorrencias():
    # "todos" (ou vazio) no ano ou no mes quer dizer periodo inteiro
    bruto_ano = (request.args.get('ano') or '').strip()
    bruto_mes = (request.args.get('mes') or '').strip()
    ano = mes = None
    if bruto_ano and bruto_ano.lower() != 'todos':
        try:
            ano = int(bruto_ano)
        except ValueError:
            return _err('Ano invalido.')
        if not (1900 <= ano <= 2999):
            return _err('Ano invalido.')
    if bruto_mes and bruto_mes.lower() != 'todos':
        try:
            mes = int(bruto_mes)
        except ValueError:
            return _err('Mes invalido.')
        if not (1 <= mes <= 12):
            return _err('Mes invalido.')
    dia = request.args.get('dia')
    d = None
    if dia:
        try:
            d = int(dia)
            if not (1 <= d <= 31):
                raise ValueError
        except (TypeError, ValueError):
            return _err('Dia invalido.')
    return jsonify(db.get_ocorrencias(ano, mes, d))


@app.route('/api/ocorrencias_meses', methods=['GET'])
@login_required
def api_ocorrencias_meses():
    """Quais meses do ano tem registro. So leitura, para pintar o seletor."""
    try:
        ano = int(request.args.get('ano'))
    except (TypeError, ValueError):
        return _err('Informe "ano".')
    if not (1900 <= ano <= 2999):
        return _err('Ano invalido.')
    return jsonify(db.meses_com_ocorrencias(ano))


@app.route('/api/ocorrencias', methods=['POST'])
@login_required
def api_salva_ocorrencia():
    d = request.get_json(silent=True) or {}
    try:
        return jsonify(db.upsert_ocorrencia(d))
    except ValueError as e:
        return _err(str(e))


@app.route('/api/ocorrencias/<int:oid>', methods=['DELETE'])
@login_required
def api_apaga_ocorrencia(oid):
    db.delete_ocorrencia(oid)
    return jsonify({'ok': True})
# ── Punicoes ─────────────────────────────────────────────────────────────────
# A lider lanca, uma lider aprova (pode ser ela mesma). So a aprovada vai para
# a coluna PUNICOES do Comparecimento — quem faz essa conta e o database.py.
@app.route('/punicoes')
@login_required
def punicoes_page():
    # Aprovar, recusar e desfazer: so Acesso total (a trava de verdade esta
    # na rota da decisao; aqui e so para a tela nao mostrar os botoes)
    return render_template('punicoes.html', unidades=_todas_unidades(),
                           pode_decidir=session.get('role') in PAPEIS_ADMIN)


def _pun_periodo():
    """ano/mes/dia da query string, no mesmo formato da rota de Faltas."""
    ano = mes = dia = None
    try:
        b = (request.args.get('ano') or '').strip()
        if b and b.lower() != 'todos':
            ano = int(b)
        b = (request.args.get('mes') or '').strip()
        if b and b.lower() != 'todos':
            mes = int(b)
        b = (request.args.get('dia') or '').strip()
        if b:
            dia = int(b)
    except ValueError:
        return None
    if ano is not None and not (1900 <= ano <= 2999):
        return None
    if mes is not None and not (1 <= mes <= 12):
        return None
    if dia is not None and not (1 <= dia <= 31):
        return None
    return ano, mes, dia


@app.route('/api/punicoes', methods=['GET'])
@login_required
def api_punicoes():
    per = _pun_periodo()
    if per is None:
        return _err('Periodo invalido.')
    return jsonify(db.get_punicoes_pedidos(*per))


@app.route('/api/punicoes', methods=['POST'])
@login_required
def api_salva_punicao():
    d = request.get_json(silent=True) or {}
    uni = str(d.get('unidade') or '').strip()
    if uni and uni not in _todas_unidades():
        return _err('Unidade invalida: ' + uni)
    try:
        return jsonify(db.upsert_punicao_pedido(d, session.get('username') or ''))
    except ValueError as e:
        return _err(str(e))


@app.route('/api/punicoes/<int:pid>', methods=['DELETE'])
@login_required
def api_apaga_punicao(pid):
    try:
        db.delete_punicao_pedido(pid)
    except ValueError as e:
        return _err(str(e), 409)
    return jsonify({'ok': True})


@app.route('/api/punicoes/<int:pid>/decisao', methods=['POST'])
@login_required
def api_decide_punicao(pid):
    if session.get('role') not in PAPEIS_ADMIN:
        return _err('Só quem tem Acesso total pode aprovar, recusar ou desfazer punições.', 403)
    d = request.get_json(silent=True) or {}
    try:
        return jsonify(db.decide_punicao(pid, str(d.get('status') or ''),
                                         session.get('username') or ''))
    except ValueError as e:
        return _err(str(e))


@app.route('/api/punicoes_pendentes', methods=['GET'])
@login_required
def api_punicoes_pendentes():
    """So o numero, para o contador da barra lateral."""
    return jsonify({'n': db.count_punicoes_pendentes()})


@app.route('/api/punicoes_motivos', methods=['GET'])
@login_required
def api_punicoes_motivos():
    return jsonify(db.get_punicoes_motivos())


@app.route('/api/punicoes_motivos', methods=['POST'])
@login_required
def api_cria_punicao_motivo():
    d = request.get_json(silent=True) or {}
    try:
        return jsonify(db.create_punicao_motivo(d.get('nome'), d.get('cor'))), 201
    except ValueError as e:
        return _err(str(e))
# ── Punicoes vindas da Confirmacao (o "+" da linha) ─────────────────────────
# So vê o "+" quem e 'personalizado' e tem a tela PUNICOES marcada no cadastro.
# Quem barra de verdade e esta funcao, nas duas rotas abaixo: esconder o botao
# na tela e so conforto.
def _ve_mais_punicao():
    try:
        if session.get('role') != 'personalizado':
            return False
        return 'punicoes' in {str(t).strip().lower()
                              for t in (_perm_sessao().get('telas') or [])}
    except Exception:
        return False


def _todas_unidades():
    """Todas as unidades do cadastro, sem o recorte do acesso personalizado.
    Quem cuida das punicoes lanca punicao de qualquer unidade, mesmo sem
    enxergar o Hora a Hora delas."""
    try:
        return [u['nome'] for u in (db.get_unidades() or [])] or UNITS_FALLBACK
    except Exception:
        return UNITS_FALLBACK


def _pun_equipe():
    """Todos os funcionarios ativos, um por unidade em que estao — so das
    unidades que existem no cadastro."""
    validas = _todas_unidades()
    out = []
    for e in (db.get_employees(active=True) or []):
        nome = ' '.join(str(e.get('name') or '').split())
        if nome and e.get('unit') in validas:
            out.append({'nome': nome, 'unidade': e['unit'],
                        'lider': (e.get('funcao') or '') == 'LIDER'})
    out.sort(key=lambda x: (_sem_acento(x['nome']), x['unidade']))
    return out


def _pun_lider_da(unidade, equipe):
    for e in equipe:
        if e['unidade'] == unidade and e['lider']:
            return e['nome'].upper()
    return ''


def _pun_unidade_planilha(conf):
    """A unidade da planilha ("RONDÔNIA - PV", "Marabá"...) traduzida para a
    do sistema. '' quando nao da para saber."""
    import re as _re
    validas = _todas_unidades()

    def _chave(t):
        k = _re.sub(r'\s*-\s*[A-Z]{2,3}$', '', _sem_acento(t))
        return k.replace('SAO LUIZ', 'SAO LUIS')
    k = _chave(conf.get('unidade'))
    if not k:
        return ''
    for u in validas:
        if _chave(u) == k:
            return u
    try:
        for uni, bairros in (db.get_bairros_por_unidade() or {}).items():
            if uni in validas and any(_chave(b) == k for b in (bairros or [])):
                return uni
    except Exception:
        pass
    return ''


def _pun_escolhe_unidade(unidades, preferida):
    """Em qual unidade a punicao cai, entre as que a pessoa esta no cadastro."""
    if preferida and preferida in unidades:
        return preferida
    if len(unidades) == 1:
        return unidades[0]
    return ''              # em mais de uma unidade: escolhe na aba Punicoes

def _pun_data_da_conf(conf):
    """A data da linha da Confirmacao (DD/MM/AAAA) em AAAA-MM-DD. Linha sem
    data valida: hoje."""
    try:
        return datetime.strptime(str(conf.get('data_str') or '').strip(),
                                 '%d/%m/%Y').strftime('%Y-%m-%d')
    except ValueError:
        return datetime.now().strftime('%Y-%m-%d')


def _pun_unidade_do_dia(nome, conf):
    """A unidade em que a pessoa esta no Hora a Hora no dia da linha. So
    responde quando e UMA unidade; senao '' e vale a regra de antes."""
    alvo = db._nome_chave(nome)
    if not alvo:
        return ''
    validas, dias, achadas = set(_todas_unidades()), _dias_agend(), set()
    try:
        for a in (db.get_appointments_by_date(_pun_data_da_conf(conf)) or []):
            u = a.get('unit') or ''
            if u not in validas or _eh_agend_dia(u, dias):
                continue
            if any(isinstance(x, dict) and db._nome_chave(x.get('name')) == alvo
                   for x in (a.get('rows') or [])):
                achadas.add(u)
    except Exception:
        return ''
    return achadas.pop() if len(achadas) == 1 else ''
def _resolve_tmk_conf(conf):
    """Da linha da Confirmacao, quem e o TMK NO CADASTRO.

    1) nome igual ao do cadastro (sem ligar para acento e maiuscula);
    2) senao, o primeiro nome, dentro da unidade da planilha — e so se for
       UMA pessoa so ("ANDRE DA SILVA" em RONDONIA -> o unico Andre de la).
    Nao achou: achou=False e tmk vazio. Nunca grava o nome da planilha como
    TMK — ele nao existe no Comparecimento e a punicao sumiria."""
    equipe = _pun_equipe()
    da_planilha = _pun_unidade_planilha(conf)
    alvo = _sem_acento(conf.get('tmk'))
    nome = ''
    if alvo:
        iguais = {e['nome'] for e in equipe if _sem_acento(e['nome']) == alvo}
        if len(iguais) == 1:
            nome = iguais.pop()
        elif da_planilha:
            primeiro = alvo.split()[0]
            nomes = {e['nome'] for e in equipe
                     if e['unidade'] == da_planilha
                     and _sem_acento(e['nome']).split()[0] == primeiro}
            if len(nomes) == 1:
                nome = nomes.pop()
    if nome:
        unidades = [e['unidade'] for e in equipe if e['nome'] == nome]
        # primeiro, onde ela esta no Hora a Hora naquele dia
        unidade = (_pun_unidade_do_dia(nome, conf) or
                   _pun_escolhe_unidade(unidades, da_planilha))
    else:
        unidade = da_planilha
    return {'achou': bool(nome), 'tmk': nome, 'unidade': unidade,
            'lider': _pun_lider_da(unidade, equipe) if unidade else '',
            'planilha': (conf.get('tmk') or '').strip(), 'equipe': equipe}


@app.route('/api/punicoes/conf_tmk/<int:cid>', methods=['GET'])
@login_required
def api_punicoes_conf_tmk(cid):
    """Ao abrir o "+": quem o sistema achou no cadastro. Se nao achou, manda
    a lista de todos os funcionarios para ela procurar e escolher."""
    if not _ve_mais_punicao():
        return _err('Sem permissao.', 403)
    conf = db.get_confirmacao(cid)
    if not conf:
        return _err('Essa linha nao existe mais na Confirmacao.', 404)
    r = _resolve_tmk_conf(conf)
    if r['achou']:
        r.pop('equipe')
    else:
        r['equipe'] = [{'nome': e['nome'], 'unidade': e['unidade'],
                        'lider': _pun_lider_da(e['unidade'], r['equipe'])}
                       for e in r['equipe']]
    return jsonify(r)


@app.route('/api/punicoes/da_confirmacao', methods=['POST'])
@login_required
def api_punicao_da_confirmacao():
    if not _ve_mais_punicao():
        return _err('Sem permissao para enviar punicoes.', 403)
    d = request.get_json(silent=True) or {}
    try:
        cid = int(d.get('conf_id'))
    except (TypeError, ValueError):
        return _err('Linha da confirmacao invalida.')
    conf = db.get_confirmacao(cid)
    if not conf:
        return _err('Essa linha nao existe mais na Confirmacao.', 404)
        # a data da punicao e a da linha da Confirmacao (coluna DATA, DD/MM/AAAA);
    # so se a linha estiver sem data e que vale o dia de hoje
    try:
        data = datetime.strptime(str(conf.get('data_str') or '').strip(),
                                 '%d/%m/%Y').strftime('%Y-%m-%d')
    except ValueError:
        data = datetime.now().strftime('%Y-%m-%d')
    r = _resolve_tmk_conf(conf)
    escolhido = ' '.join(str(d.get('tmk') or '').split())
    if escolhido:
        # ela escolheu na busca: tem que ser alguem do cadastro
        unidades = [e['unidade'] for e in r['equipe'] if e['nome'] == escolhido]
        if not unidades:
            return _err('"%s" nao esta no cadastro de funcionarios.' % escolhido)
        pedida = str(d.get('unidade') or '').strip()
        unidade = (_pun_unidade_do_dia(escolhido, conf) or
                   _pun_escolhe_unidade(unidades, pedida if pedida in unidades
                                        else r['unidade']))
        nome, lider = escolhido, _pun_lider_da(unidade, r['equipe']) if unidade else ''
    elif r['achou']:
        nome, unidade, lider = r['tmk'], r['unidade'], r['lider']
    else:
        return _err('Nao achei "%s" no cadastro. Escolha o TMK.' % (r['planilha'] or 'o TMK'))
    try:
        pedido, ja = db.cria_punicao_da_conf(cid, data, {
            'tmk': nome, 'unidade': unidade, 'lider': lider,
            'atendente': conf.get('atendente'), 'contato': conf.get('contato'),
            'obs': str(d.get('obs') or '').strip(),
        }, session.get('username') or '')
    except ValueError as e:
        return _err(str(e))
    pedido['ja_existia'] = ja
    return jsonify(pedido), (200 if ja else 201)


@app.route('/api/punicoes/conf_enviadas', methods=['GET'])
@login_required
def api_punicoes_conf_enviadas():
    """Quais linhas do dia ja foram enviadas — para pintar o "+" de verde."""
    if not _ve_mais_punicao():
        return _err('Sem permissao.', 403)
    ids = [x for x in (request.args.get('ids') or '').split(',') if x.strip()]
    return jsonify({str(k): v for k, v in db.punicoes_por_conf(ids).items()})
@app.route('/acompanhamento-tmk')
@login_required
def acompanhamento_tmk_page():
    return render_template('acompanhamento_tmk.html')


@app.route('/api/acompanhamento_tmk', methods=['GET'])
@login_required
def api_acomp_tmk():
    """Desempenho individual no periodo, por pessoa e por unidade.

    Tudo sai do que ja existe: o Hora a Hora da cada unidade (agendamentos),
    o Comparecimento (comparecimentos, vendas e punicoes) e as unidades
    reservadas LEADS:: (leads por TMK). Nada de tabela nova.

    Parametros: ano, mes e, opcionalmente, dia (1..31).
    """
    try:
        ano = int(request.args.get('ano'))
        mes = int(request.args.get('mes'))
    except (TypeError, ValueError):
        return _err('Informe "ano" e "mes".')
    if not (1 <= mes <= 12) or not (1900 <= ano <= 2999):
        return _err('Ano ou mes invalido.')

    alvo = None
    dia = request.args.get('dia')
    if dia:
        try:
            d = int(dia)
            if not (1 <= d <= 31):
                raise ValueError
            alvo = '%04d-%02d-%02d' % (ano, mes, d)
        except (TypeError, ValueError):
            return _err('Dia invalido.')

    # tela marcada = ve tudo: o recorte por unidade vale so para o Hora a Hora
    validas = set(_todas_unidades())
    lead_keys = _lead_keys()
    pessoas = {}

    def pega(nome):
        p = pessoas.get(nome)
        if p is None:
            p = {'leads': 0, 'unidades': {}}
            pessoas[nome] = p
        return p

    def celula(p, unidade, data):
        u = p['unidades'].get(unidade)
        if u is None:
            u = {'leads': 0, 'ag': 0, 'comp': 0, 'vendas': 0, 'pun': 0, 'dias': {}}
            p['unidades'][unidade] = u
        d = u['dias'].get(data)
        if d is None:
            d = {'ag': 0, 'comp': 0, 'vendas': 0, 'pun': 0}
            u['dias'][data] = d
        return u, d

    def inteiro(v):
        try:
            return int(v or 0)
        except (TypeError, ValueError):
            return 0

    # o sabado chega aqui ja dentro da unidade de destino; as linhas LEADS::
    # passam intactas, como antes
    for a in _redistribui_sabado(db.get_appointments_by_month(ano, mes) or []):
        data = a.get('date') or ''
        if alvo and data != alvo:
            continue
        unit = a.get('unit') or ''

        # ── leads por TMK: moram nas unidades reservadas LEADS:: ──
        if unit.startswith(LEADS_PREFIX):
            real = unit[len(LEADS_PREFIX):]
            for r in (a.get('rows') or []):
                if not isinstance(r, dict):
                    continue
                nome = (r.get('name') or '').strip()
                if not nome:
                    continue
                ld = r.get('lead') or {}
                n = sum(inteiro(ld.get(k)) for k in lead_keys)
                if not n:
                    continue
                p = pega(nome)
                p['leads'] += n
                if real in validas:
                    u, _d = celula(p, real, data)
                    u['leads'] += n
            continue

        if unit not in validas:
            continue

        # ── Hora a Hora: agendamentos ──
        for r in (a.get('rows') or []):
            if not isinstance(r, dict):
                continue
            nome = (r.get('name') or '').strip()
            if not nome:
                continue
            slots = r.get('slots') or {}
            tot = sum(inteiro(slots.get(s['key'])) for s in TIME_SLOTS)
            tot += inteiro(r.get('inclusao'))
            if not tot:
                continue
            u, d = celula(pega(nome), unit, data)
            u['ag'] += tot
            d['ag'] += tot

        # ── Comparecimento, vendas e punicoes ──
        cd = a.get('comparecimento_data') or {}
        if not isinstance(cd, dict):
            continue
        for nome, v in cd.items():
            if not isinstance(nome, str):
                continue
            if nome.startswith('__') and nome.endswith('__'):
                continue
            nm = nome.strip()
            n = inteiro(v)
            if not nm or not n:
                continue
            u, d = celula(pega(nm), unit, data)
            u['comp'] += n
            d['comp'] += n
        for chave, mapa in (('vendas', cd.get('__vendas__')),
                            ('pun', cd.get('__punicoes__'))):
            if not isinstance(mapa, dict):
                continue
            for nome, v in mapa.items():
                nm = (nome or '').strip()
                n = inteiro(v)
                if not nm or not n:
                    continue
                u, d = celula(pega(nm), unit, data)
                u[chave] += n
                d[chave] += n

    # quem e lider vem do cadastro de Funcionarios
    lideres = set()
    try:
        for e in (db.get_employees() or []):
            if (e.get('funcao') or '') == 'LIDER':
                lideres.add((e.get('name') or '').strip().upper())
    except Exception:
        pass

    saida = []
    for nome, p in pessoas.items():
        unidades = []
        dias_trab = set()
        tot = {'ag': 0, 'comp': 0, 'vendas': 0, 'pun': 0}
        for un, u in p['unidades'].items():
            dias = []
            for data in sorted(u['dias'].keys()):
                d = u['dias'][data]
                if d['ag'] or d['comp'] or d['vendas'] or d['pun']:
                    dias.append({'data': data, 'ag': d['ag'], 'comp': d['comp'],
                                 'vendas': d['vendas'], 'pun': d['pun']})
                if d['ag']:
                    dias_trab.add(data)          # dia trabalhado = dia com agendamento
            unidades.append({'unidade': un, 'leads': u['leads'], 'ag': u['ag'],
                             'comp': u['comp'], 'vendas': u['vendas'],
                             'pun': u['pun'], 'dias': dias})
            for k in tot:
                tot[k] += u[k]
        if not (tot['ag'] or tot['comp'] or tot['vendas'] or tot['pun'] or p['leads']):
            continue
        unidades.sort(key=lambda x: -x['ag'])
        saida.append({
            'nome': nome,
            'lider': nome.strip().upper() in lideres,
            'dias': len(dias_trab),
            'leads': p['leads'],
            'ag': tot['ag'], 'comp': tot['comp'],
            'vendas': tot['vendas'], 'pun': tot['pun'],
            'adv': [], 'fal': [], 'ates': [],
            'unidades': unidades,
        })
    # ocorrencias da aba Faltas / Advertencias, pelo tipo de cada flag
    try:
        ocor = db.ocorrencias_por_tmk(ano, mes, int(dia) if dia else None)
    except Exception:
        ocor = {}
    for p in saida:
        o = ocor.get(p['nome']) or {}
        p['adv']  = o.get('adv', [])
        p['fal']  = o.get('falta', [])
        p['ates'] = o.get('atestado', [])
    # lideres primeiro; dentro de cada grupo, quem mais agendou
    saida.sort(key=lambda x: (0 if x['lider'] else 1, -x['ag']))
    return jsonify(saida)
# ── Acompanhamento TMK ───────────────────────────────────────────────────────
@app.route('/acompanhamento')
@login_required
def acompanhamento_page():
    return render_template('acompanhamento.html')
@app.route('/api/acompanhamento/<date>', methods=['GET'])
@login_required
def api_get_acomp(date):
    if not _valid_date(date):
        return _err('Data inválida. Use YYYY-MM-DD.')
    linhas = db.get_acomp_dia(date)
    if linhas:
        return jsonify({'unit': ACOMP_UNIT, 'date': date, 'leader': '',
                        'rows': linhas, 'comparecimento_data': {}})
    appt = db.get_appointment(ACOMP_UNIT, date)
    return jsonify(appt or {})
@app.route('/api/acompanhamento/<date>', methods=['POST'])
@login_required
def api_save_acomp(date):
    if not _valid_date(date):
        return _err('Data inválida. Use YYYY-MM-DD.')
    data = request.get_json(silent=True) or {}
    rows = data.get('rows', [])
    if not isinstance(rows, list):
        return _err('Campo "rows" deve ser lista.')
    db.upsert_appointment(ACOMP_UNIT, date, '', rows)
    return jsonify({'ok': True})
@app.route('/api/acompanhamento_mes', methods=['GET'])
@login_required
def api_acomp_mes():
    """Todos os dias do mês de uma vez — usado no Resumo do Mês da tela."""
    try:
        ano = int(request.args.get('ano'))
        mes = int(request.args.get('mes'))
    except (TypeError, ValueError):
        return _err('Informe ano e mes válidos.')
    lidos = db.get_acomp_mes(ano, mes)
    if lidos is not None:
        return jsonify([{'date': a['date'], 'rows': a['rows']} for a in lidos])
    out = [{'date': a['date'], 'rows': a['rows']}
           for a in db.get_appointments_by_month(ano, mes) if a['unit'] == ACOMP_UNIT]
    return jsonify(out)

@app.route('/api/meses_com_dados', methods=['GET'])
@login_required
def api_meses_com_dados():
    """Meses do ano que ja tem lancamento no Acompanhamento Unidades."""
    try:
        ano = int(request.args.get('ano'))
    except (TypeError, ValueError):
        return _err('Informe um ano válido.')
    if not (1900 <= ano <= 2999):
        return _err('Ano fora do intervalo.')
    return jsonify(db.meses_com_dados(ano, ACOMP_UNIT))


@app.route('/api/meses_com_agendamentos', methods=['GET'])
@login_required
def api_meses_com_agendamentos():
    """Meses do ano em que a unidade tem lancamento no Hora a Hora."""
    unit = request.args.get('unit')
    if unit:
        unit = unquote(unit)
    if not _valid_unit(unit):
        return _err(f'Unidade inválida: {unit}')
    try:
        ano = int(request.args.get('ano'))
    except (TypeError, ValueError):
        return _err('Informe um ano válido.')
    if not (1900 <= ano <= 2999):
        return _err('Ano fora do intervalo.')
    return jsonify(db.meses_com_agendamentos(ano, unit))
# ── Fechamento do dia ────────────────────────────────────────────────────────
# Guarda o preenchimento na mesma tabela de appointments, com um "unit"
# reservado — mesmo padrao do Acompanhamento e dos Leads Recebidos, entao
# nao precisa de tabela nova nem de migracao.

@app.route('/fechamento')
@login_required
def fechamento_page():
    return render_template('fechamento.html')

@app.route('/api/fechamento/<date>', methods=['GET'])
@login_required
def api_get_fechamento(date):
    if not _valid_date(date):
        return _err('Data inválida. Use YYYY-MM-DD.')
    # Le das tabelas organizadas do Fechamento. Se o dia nao estiver la, ou der
    # erro, cai no jeito antigo: o JSON do appointments.
    dia = db.get_fechamento_dia(date)
    if dia:
        return jsonify(dia)
    appt = db.get_appointment(FECH_UNIT, date)
    linhas = (appt or {}).get('rows') or []
    return jsonify(linhas[0] if isinstance(linhas, list) and linhas else {})
def _espelha_leads_recebidos(date, dados):
    """O Fechamento vira o historico do Leads Recebidos.

    O dia passa a ser exatamente o que foi preenchido la: uma linha por
    unidade x canal, so os canais com numero. Canal zerado nao vira linha,
    e o que estava no dia antes e substituido — o Fechamento manda.
    """
    linhas, nomes = [], []
    for u in (dados.get('unidades') or []):
        if not isinstance(u, dict):
            continue
        local = (u.get('nome') or '').strip().upper()
        if not local:
            continue
        for c in (u.get('canais') or []):
            if not isinstance(c, dict):
                continue
            try:
                leads = int(float(c.get('leads') or 0))
                ags   = int(float(c.get('ags') or 0))
            except (TypeError, ValueError):
                continue
            if leads <= 0 and ags <= 0:
                continue
            linhas.append({'local':   local,
                           'agencia': (c.get('rot') or '').strip().upper(),
                           'leads':   leads,
                           'ag':      ags})
            if local not in nomes:
                nomes.append(local)

    db.upsert_appointment(LEADSAG_UNIT, date, '', linhas)

    # O LOCAL precisa existir na lista, senao o seletor da tela nao casa com
    # o valor gravado. Criar e idempotente: se ja existe, da ValueError e segue.
    for nome in nomes:
        try:
            db.create_lead_opcao('local', nome)
        except Exception:
            pass
# ── Fechamento -> Acompanhamento Unidades ───────────────────────────────────
# As siglas do Fechamento sao o mesmo numero que a coluna AGENDAM. do
# Acompanhamento espera. O mapa diz para qual linha cada sigla vai; os nomes
# sao resolvidos contra o cadastro na hora de gravar, sem acento e sem
# maiuscula. Assim, renomear uma unidade nao quebra o espelhamento calado.
SIGLA_DESTINO = {
    'JB':    ('PARÁ', 'José Bonifácio'),
    'TL':    ('PARÁ', 'Telegrafo'),
    'CN':    ('PARÁ', 'Cidade Nova'),
    'AM':    ('PARÁ', 'Augusto'),
    'ANA':   ('PARÁ', 'Ananindeua'),
    'MAR':   ('PARÁ', 'Marambaia'),
    'CAST':  ('PARÁ', 'Castanhal'),
    'JUR':   ('PARÁ', 'Jurunas'),
    'MB':    ('PARÁ', 'Marabá'),
    'CAP':   ('PARÁ', 'Capanema'),
    'MAN 1': ('MANAUS', ''),
    'MAN 2': ('MANOA', ''),
    'MAN 3': ('MANAUS CENTRO', ''),
    'MA':    ('SÃO LUIS', ''),
    'FORT':  ('FORTALEZA', ''),
    'RON':   ('RONDONIA', ''),
}


def _sem_acento(txt):
    import unicodedata
    t = unicodedata.normalize('NFKD', str(txt or '')).encode('ascii', 'ignore').decode()
    return ' '.join(t.split()).strip().upper()


def _espelha_acompanhamento(date, dados):
    """Joga as siglas do Fechamento na coluna AGENDAM. do Acompanhamento.

    So toca no campo 'ag' da linha correspondente: EXAMES, PATOL., DUPLIC. e
    o resto ficam como estao. O Fechamento manda: sigla zerada ou apagada
    zera o AGENDAM., e a linha que fica toda zerada sai. Linha que ainda nao
    existe no dia e criada. Fechamento todo vazio nao mexe em nada.
    """
    siglas = dados.get('siglas')
    if not isinstance(siglas, dict):
        return

    # O destino e o dia AGENDADO PARA, nao o dia do fechamento. Sem data
    # valida nao espelha nada: gravar no dia errado e pior do que nao
    # gravar, porque ninguem percebe o erro.
    data_alvo = str(dados.get('data_alvo') or '').strip()
    if not _valid_date(data_alvo):
        return
    try:
        unidades = db.get_unidades() or []
    except Exception:
        return
    uni_por_chave = {}
    for u in unidades:
        nome = u.get('nome') or ''
        if nome:
            uni_por_chave[_sem_acento(nome)] = nome

    bai_por_unidade = {}
    try:
        for b in (db.get_bairros() or []):
            un = b.get('unidade') or ''
            nm = b.get('nome') or ''
            if un and nm:
                bai_por_unidade.setdefault(_sem_acento(un), {})[_sem_acento(nm)] = nm
    except Exception:
        pass

    # O Fechamento manda no AGENDAM.: TODAS as siglas conhecidas entram,
    # inclusive as zeradas ou apagadas. Sigla que nao veio vale zero, e o
    # zero tambem e copiado — assim o Acompanhamento nunca fica com um numero
    # que ja saiu do Fechamento.
    enviados = {str(k).strip().upper(): v for k, v in siglas.items()}
    alvo = {}
    soma = 0
    for sigla, destino in SIGLA_DESTINO.items():
        try:
            n = int(float(enviados.get(sigla) or 0))
        except (TypeError, ValueError):
            continue                       # valor estranho: nao mexe nessa linha
        n = max(0, n)
        rot_uni, rot_bai = destino
        uni = uni_por_chave.get(_sem_acento(rot_uni))
        if not uni:
            continue
        if rot_bai:
            bai = (bai_por_unidade.get(_sem_acento(rot_uni)) or {}).get(_sem_acento(rot_bai))
            if not bai:
                continue
        else:
            bai = uni
        chave = (_sem_acento(uni), _sem_acento(bai))
        if chave not in alvo:
            alvo[chave] = {'uni': uni, 'bai': bai, 'n': 0}
        alvo[chave]['n'] += n
        soma += n

    # Fechamento todo vazio nao mexe em nada: e a tela recem-aberta salvando
    # sozinha, nao alguem zerando o dia.
    if soma <= 0:
        return

    def _vazio(v):
        if v is None or str(v).strip() == '':
            return True
        try:
            return float(v) == 0
        except (TypeError, ValueError):
            return False                   # texto escrito: a linha tem conteudo

    atual = db.get_appointment(ACOMP_UNIT, data_alvo) or {}
    linhas = atual.get('rows') or []
    if not isinstance(linhas, list):
        linhas = []

    vistos = set()
    ficam = []
    for l in linhas:
        if not isinstance(l, dict):
            ficam.append(l)
            continue
        un = l.get('unidade') or ''
        chave = (_sem_acento(un), _sem_acento(l.get('bairro') or un))
        if chave in alvo:
            vistos.add(chave)
            tinha = not _vazio(l.get('ag'))
            l['ag'] = alvo[chave]['n']     # o Fechamento manda, zero inclusive
            # a linha que o Fechamento acabou de zerar e ficou toda vazia sai.
            # Linha que ja estava zerada (ex.: "Gerar todas as unidades") fica.
            if tinha and all(_vazio(v) for k, v in l.items()
                             if k not in ('unidade', 'bairro')):
                continue
        ficam.append(l)

    for chave, it in alvo.items():
        if chave in vistos or it['n'] <= 0:
            continue
        ficam.append({'unidade': it['uni'], 'bairro': it['bai'], 'ag': it['n'],
                      'ex': 0, 'pa': 0, 'du': 0, 'ue': 0, 'ca': 0,
                      'ge': 0, 'na': 0})

    db.upsert_appointment(ACOMP_UNIT, data_alvo, '', ficam)

@app.route('/api/fechamento/<date>', methods=['POST'])
@login_required
def api_save_fechamento(date):
    if not _valid_date(date):
        return _err('Data inválida. Use YYYY-MM-DD.')
    dados = request.get_json(silent=True)
    if not isinstance(dados, dict):
        return _err('Envie um objeto com os dados do fechamento.')
    db.upsert_appointment(FECH_UNIT, date, '', [dados])
    _espelha_leads_recebidos(date, dados)
    _espelha_acompanhamento(date, dados)
    return jsonify({'ok': True})
# ── Leads Recebidos (por local e agência) ────────────────────────────────────
LEADSAG_UNIT = "LEADSAG::GERAL"
@app.route('/leads-recebidos')
@login_required
def leads_recebidos_page():
    return render_template('leads_recebidos.html')
@app.route('/api/leads_recebidos/<date>', methods=['GET'])
@login_required
def api_get_leadsag(date):
    if not _valid_date(date):
        return _err('Data inválida. Use YYYY-MM-DD.')
    linhas = db.get_leads_dia(LEADSAG_UNIT, date)
    if linhas:
        return jsonify({'unit': LEADSAG_UNIT, 'date': date, 'leader': '',
                        'rows': linhas, 'comparecimento_data': {}})
    appt = db.get_appointment(LEADSAG_UNIT, date)
    return jsonify(appt or {})
@app.route('/api/leads_recebidos/<date>', methods=['POST'])
@login_required
def api_save_leadsag(date):
    if not _valid_date(date):
        return _err('Data inválida. Use YYYY-MM-DD.')
    data = request.get_json(silent=True) or {}
    rows = data.get('rows', [])
    if not isinstance(rows, list):
        return _err('Campo "rows" deve ser lista.')
    db.upsert_appointment(LEADSAG_UNIT, date, '', rows)
    return jsonify({'ok': True})
@app.route('/api/leads_recebidos_mes', methods=['GET'])
@login_required
def api_leadsag_mes():
    """Todos os dias do mês de uma vez — usado no Resumo Geral."""
    try:
        ano = int(request.args.get('ano'))
        mes = int(request.args.get('mes'))
    except (TypeError, ValueError):
        return _err('Informe ano e mes válidos.')
    lidos = db.get_leads_mes(LEADSAG_UNIT, ano, mes)
    if lidos is not None:
        return jsonify([{'date': a['date'], 'rows': a['rows']} for a in lidos])
    out = [{'date': a['date'], 'rows': a['rows']}
           for a in db.get_appointments_by_month(ano, mes) if a['unit'] == LEADSAG_UNIT]
    return jsonify(out)
# ── Leads HxH (leads recebidos hora a hora) ──────────────────────────────────
LEADSHH_UNIT = "LEADSHH::GERAL"
@app.route('/leads-hxh')
@login_required
def leads_hxh_page():
    return render_template('leads_hxh.html')
@app.route('/api/leads_hxh/<date>', methods=['GET'])
@login_required
def api_get_leadshh(date):
    if not _valid_date(date):
        return _err('Data inválida. Use YYYY-MM-DD.')
    linhas = db.get_leads_dia(LEADSHH_UNIT, date)
    if linhas:
        return jsonify({'unit': LEADSHH_UNIT, 'date': date, 'leader': '',
                        'rows': linhas, 'comparecimento_data': {}})
    appt = db.get_appointment(LEADSHH_UNIT, date)
    return jsonify(appt or {})
@app.route('/api/leads_hxh/<date>', methods=['POST'])
@login_required
def api_save_leadshh(date):
    if not _valid_date(date):
        return _err('Data inválida. Use YYYY-MM-DD.')
    data = request.get_json(silent=True) or {}
    rows = data.get('rows', [])
    if not isinstance(rows, list):
        return _err('Campo "rows" deve ser lista.')
    db.upsert_appointment(LEADSHH_UNIT, date, '', rows)
    return jsonify({'ok': True})
@app.route('/api/leads_hxh_mes', methods=['GET'])
@login_required
def api_leadshh_mes():
    """Todos os dias do mês de uma vez — alimenta os indicadores do topo."""
    try:
        ano = int(request.args.get('ano'))
        mes = int(request.args.get('mes'))
    except (TypeError, ValueError):
        return _err('Informe ano e mes válidos.')
    lidos = db.get_leads_mes(LEADSHH_UNIT, ano, mes)
    if lidos is not None:
        return jsonify([{'date': a['date'], 'rows': a['rows']} for a in lidos])
    out = [{'date': a['date'], 'rows': a['rows']}
           for a in db.get_appointments_by_month(ano, mes) if a['unit'] == LEADSHH_UNIT]
    return jsonify(out)
@app.route('/api/lead_opcoes', methods=['GET'])
@login_required
def api_list_lead_opcoes():
    # Sem ?tipo=, devolve o mapa de nomes, como a tela de Leads Recebidos espera.
    # Com ?tipo=, devolve os registros com id — e o que permite remover.
    tipo = (request.args.get('tipo') or '').strip().lower()
    if tipo:
        return jsonify(db.get_lead_opcoes(tipo))
    return jsonify(db.get_lead_opcoes_mapa())
@app.route('/api/lead_opcoes', methods=['POST'])
@admin_required
def api_create_lead_opcao():
    data = request.get_json(silent=True) or {}
    try:
        return jsonify(db.create_lead_opcao(data.get('tipo'), data.get('nome'))), 201
    except ValueError as e:
        return _err(str(e))
@app.route('/api/lead_opcoes/<int:oid>', methods=['DELETE'])
@admin_required
def api_delete_lead_opcao(oid):
    db.delete_lead_opcao(oid)
    return jsonify({'ok': True})
# ── Equipe de Confirmação (Configuração) ─────────────────────────────────────
@app.route('/configuracao/equipe')
@admin_required
def equipe_page():
    return render_template('equipe.html', atendentes=_atendentes(), atendente=None)
@app.route('/api/atendentes', methods=['GET'])
@login_required
def api_list_atendentes():
    return jsonify(db.get_atendentes())
@app.route('/api/atendentes', methods=['POST'])
@admin_required
def api_create_atendente():
    data = request.get_json(silent=True) or {}
    try:
        return jsonify(db.create_atendente(data.get('nome'))), 201
    except ValueError as e:
        return _err(str(e))
@app.route('/api/users/<int:uid>/permissoes', methods=['POST'])
@admin_required
def api_set_user_permissoes(uid):
    data = request.get_json(silent=True) or {}
    try:
        return jsonify(db.set_user_permissoes(uid, data.get('permissoes')))
    except ValueError as e:
        return _err(str(e))
@app.route('/api/atendentes/<int:aid>/nome', methods=['POST'])
@admin_required
def api_rename_atendente(aid):
    data = request.get_json(silent=True) or {}
    try:
        return jsonify(db.renomear_atendente(aid, data.get('nome')))
    except ValueError as e:
        return _err(str(e))
@app.route('/api/atendentes/<int:aid>', methods=['DELETE'])
@admin_required
def api_delete_atendente(aid):
    alvo = next((a for a in db.get_atendentes() if a['id'] == aid), None)
    if not alvo:
        return _err('Pessoa não encontrada.', 404)
    n = db.count_confirmacoes_atendente(alvo['nome'])
    if n > 0:
        return _err(f"Não dá para remover: '{alvo['nome']}' tem {n} confirmação(ões) registrada(s).", 409)
    db.delete_atendente(aid)
    return jsonify({'ok': True})
# ── API: Siglas do Fechamento ────────────────────────────────────────────────
@app.route('/api/siglas', methods=['GET'])
@login_required
def api_list_siglas():
    return jsonify(db.get_siglas())
@app.route('/api/siglas', methods=['POST'])
@login_required
def api_create_sigla():
    data = request.get_json(silent=True) or {}
    try:
        return jsonify(db.create_sigla(data.get('nome'))), 201
    except ValueError as e:
        return _err(str(e))
@app.route('/api/siglas/<nome>', methods=['DELETE'])
@admin_required
def api_delete_sigla(nome):
    nome = unquote(nome).strip().upper()
    if not any(g['nome'] == nome for g in db.get_siglas()):
        return _err('Sigla não encontrada.', 404)
    db.delete_sigla(nome)
    return jsonify({'ok': True})
# -- API Externa (relatorios so-leitura, protegida por X-API-Key) --
def _ext_auth_ok():
    key = os.environ.get('EXTERNAL_API_KEY', '')
    return bool(key) and request.headers.get('X-API-Key', '') == key

@app.route('/api/externo/hora-a-hora', methods=['GET'])
@limiter.limit("60 per minute")
def api_ext_hora():
    if not _ext_auth_ok():
        return jsonify({'error': 'unauthorized'}), 401
    unidade = (request.args.get('unidade') or '').strip()
    data = (request.args.get('data') or '').strip()
    if not unidade or not data:
        return jsonify({'error': 'parametros unidade e data (YYYY-MM-DD) obrigatorios'}), 400
    appt = db.get_appointment(unidade, data) or {}
    horas = {}
    for r in (appt.get('rows') or []):
        for k, v in (r.get('slots') or {}).items():
            try:
                horas[k] = horas.get(k, 0) + int(float(v or 0))
            except Exception:
                pass
    total = sum(horas.values())
    meta_dia = 0
    try:
        ano = int(data[0:4]); mes = int(data[5:7])
        for m in (db.get_metas(ano, mes) or []):
            if (m.get('unidade') or '') == unidade and not (m.get('bairro') or ''):
                meta_dia = m.get('meta_dia') or 0
                break
    except Exception:
        pass
    lista = [{'hora': k, 'ags': horas[k]} for k in sorted(horas.keys()) if horas[k] > 0]
    return jsonify({'unidade': unidade, 'data': data, 'horas': lista, 'total': total, 'meta_dia': meta_dia, 'falta': max(0, (meta_dia or 0) - total)})

@app.route('/api/externo/metas', methods=['GET'])
@limiter.limit("60 per minute")
def api_ext_metas_pub():
    if not _ext_auth_ok():
        return jsonify({'error': 'unauthorized'}), 401
    try:
        ano = int(request.args.get('ano')); mes = int(request.args.get('mes'))
    except Exception:
        return jsonify({'error': 'parametros ano e mes obrigatorios'}), 400
    metas = db.get_metas(ano, mes) or []
    real_unit = {}
    real_bairro = {}
    for appt in (db.get_appointments_by_month(ano, mes) or []):
        u = appt.get('unit') or ''
        cd = appt.get('comparecimento_data') or {}
        for nm, v in cd.items():
            if nm == '__bairros__':
                for b, obj in (v or {}).items():
                    try:
                        real_bairro[(u, b)] = real_bairro.get((u, b), 0) + int((obj or {}).get('comp') or 0)
                    except Exception:
                        pass
                continue
            if nm in ('__punicoes__', '__vendas__'):
                continue
            try:
                real_unit[u] = real_unit.get(u, 0) + int(float(v or 0))
            except Exception:
                pass
    out = []
    for m in metas:
        u = m.get('unidade') or ''
        b = m.get('bairro') or ''
        real = real_bairro.get((u, b), 0) if b else real_unit.get(u, 0)
        meta_mes = m.get('meta_comp') or 0
        out.append({'unidade': u, 'bairro': b, 'meta_mes': meta_mes, 'meta_dia': m.get('meta_dia') or 0, 'meta_hora': m.get('meta_hora') or 0, 'realizado': real, 'pct': round((real / meta_mes) * 100) if meta_mes else 0})
    return jsonify({'ano': ano, 'mes': mes, 'metas': out})

@app.route('/api/externo/confirmacoes', methods=['GET'])
@limiter.limit("60 per minute")
def api_ext_confs():
    if not _ext_auth_ok():
        return jsonify({'error': 'unauthorized'}), 401
    data_str = (request.args.get('data') or '').strip()
    atendente = (request.args.get('atendente') or '').strip() or None
    if not data_str:
        return jsonify({'error': 'parametro data (DD/MM/YYYY) obrigatorio'}), 400
    confs = db.get_confirmacoes(data_str=data_str, atendente=atendente) or []
    return jsonify({'data': data_str, 'atendente': atendente, 'total': len(confs), 'confirmacoes': confs})
# ── API externa: UMA rota com toda a base (feita para Power BI) ─────────────
# Le o banco uma vez so e devolve os tres conjuntos ja prontos, sem filtro de
# periodo. Quem monta o Power BI escolhe la dentro o recorte que quer ver.
def _ext_num(v):
    try:
        return int(float(v or 0))
    except (TypeError, ValueError):
        return 0

@app.route('/api/externo/dados', methods=['GET'])
@limiter.limit("30 per minute")
def api_ext_dados():
    if not _ext_auth_ok():
        return jsonify({'error': 'unauthorized'}), 401

    regiao_de = {}
    try:
        for u in (db.get_unidades() or []):
            regiao_de[u.get('nome') or ''] = u.get('regiao') or ''
    except Exception:
        pass
    unidades_validas = set(_units())

    acomp, leads, hora = [], [], []

      # o sabado chega aqui ja dentro da unidade de destino
    for a in _redistribui_sabado(db.get_appointments_all() or []):
        unit = a.get('unit') or ''
        data = a.get('date')

        # ── Acompanhamento: uma linha por dia x unidade x bairro ──
        if unit == ACOMP_UNIT:
            for l in (a.get('rows') or []):
                if not isinstance(l, dict):
                    continue
                unidade = l.get('unidade') or ''
                ag = _ext_num(l.get('ag'))
                ex = _ext_num(l.get('ex'))
                acomp.append({
                    'data': data,
                    'regiao': regiao_de.get(unidade, ''),
                    'unidade': unidade,
                    'bairro': l.get('bairro') or '',
                    'agendamentos': ag,
                    'exames': ex,
                    'patologias': _ext_num(l.get('pa')),
                    'conversao': round(ex / ag * 100) if ag else 0,
                    'duplicado': _ext_num(l.get('du')),
                    'unidade_errada': _ext_num(l.get('ue')),
                    'cancelamento_dia_anterior': _ext_num(l.get('ca')),
                    'gestante_lactante': _ext_num(l.get('ge')),
                    'nao_agendado': _ext_num(l.get('na')),
                })
            continue

        # ── Leads recebidos: uma linha por dia x local x agencia ──
        if unit == LEADSAG_UNIT:
            for l in (a.get('rows') or []):
                if not isinstance(l, dict):
                    continue
                leads.append({
                    'data': data,
                    'local': l.get('local') or '',
                    'agencia': l.get('agencia') or '',
                    'leads': _ext_num(l.get('leads')),
                    'agendamentos': _ext_num(l.get('ag')),
                })
            continue

        # ── Hora a Hora: uma linha por dia x unidade x atendente ──
        if unit in unidades_validas:
            cd   = a.get('comparecimento_data') or {}
            puns = cd.get('__punicoes__') or {}
            vnds = cd.get('__vendas__') or {}
            for r in (a.get('rows') or []):
                if not isinstance(r, dict):
                    continue
                nome = (r.get('name') or '').strip()
                if not nome:
                    continue
                slots = r.get('slots') or {}
                total = sum(_ext_num(slots.get(s['key'])) for s in TIME_SLOTS) + _ext_num(r.get('inclusao'))
                hora.append({
                    'data': data,
                    'unidade': unit,
                    'lider': (r.get('leader') or a.get('leader') or ''),
                    'nome': nome,
                    'agendamentos': total,
                    'comparecimentos': _ext_num(cd.get(nome)),
                    'punicoes': _ext_num(puns.get(nome)),
                    'vendas': _ext_num(vnds.get(nome)),
                })

    return jsonify({
        'gerado_em': datetime.utcnow().strftime('%Y-%m-%dT%H:%M:%SZ'),
        'acompanhamento': acomp,
        'leads': leads,
        'hora_a_hora': hora,
    })
@app.route('/api/users/<int:uid>/role', methods=['POST'])
@admin_required
def api_set_user_role(uid):
    data = request.get_json(silent=True) or {}
    try:
        db.set_user_role(uid, data.get('role', 'all'))
        return jsonify({'ok': True})
    except ValueError as e:
        return _err(str(e))
# ── Troca CRM (pedidos vindos da extensao do RD Station) ─────────────────────
# O atendente pede a troca de responsavel pela extensao; o pedido cai aqui e a
# lider resolve. Cada lider cadastra o token DELA do RD: com token, o "Aprovar"
# troca no RD em nome dela; sem token, so marca como feito e a troca e na mao.
import urllib.error
from datetime import timedelta
from urllib.parse import quote

RD_DEAL_URL = 'https://crm.rdstation.com/api/v1/deals/'

def _extn_auth_ok():
    """Chave propria da extensao.

    NAO e a EXTERNAL_API_KEY: aquela da leitura dos relatorios, e esta aqui
    vai no navegador de cada operador. Se vazar, o pior que acontece e alguem
    encher a fila de pedido falso — nenhum dado sai.
    """
    key = os.environ.get('EXTN_API_KEY', '').strip()
    return bool(key) and request.headers.get('X-API-Key', '') == key

RD_API = 'https://crm.rdstation.com/api/v1/'

def _rd_get(caminho, token):
    """GET simples na API do RD. Devolve (status, texto). Nunca levanta erro."""
    url = (RD_API + caminho + ('&' if '?' in caminho else '?')
           + 'token=' + quote(token, safe=''))
    try:
        with urllib.request.urlopen(urllib.request.Request(url), timeout=12) as r:
            return r.status, r.read(2000).decode('utf-8', 'replace')
    except urllib.error.HTTPError as e:
        try:
            return e.code, e.read(300).decode('utf-8', 'replace')
        except Exception:
            return e.code, ''
    except Exception as e:
        return 0, str(e)

# ── Dados ao vivo da negociacao no RD ────────────────────────────────────────
# A extensao parou de mandar o que lia da tela do RD: unidade, etapa e
# responsavel atual chegam vazios. Em vez de consertar a leitura da pagina,
# perguntamos ao proprio RD pelo deal_id que ja esta guardado. Assim nao
# quebra de novo quando o RD mudar o layout.
from concurrent.futures import ThreadPoolExecutor
_RD_CACHE = {}          # deal_id -> (quando, dados)
_RD_CACHE_SEG = 300     # a fila recarrega a cada 15s; nao da para perguntar sempre
_RD_MAX = 30            # teto de negociacoes consultadas por carregamento
def _rd_deal(deal_id, token):
    """A negociacao inteira, como o RD devolve. {} quando nao der."""
    url = (RD_API + 'deals/' + quote(str(deal_id).strip(), safe='')
           + '?token=' + quote(str(token).strip(), safe=''))
    try:
        with urllib.request.urlopen(urllib.request.Request(url), timeout=8) as r:
            return _json.loads(r.read(200000).decode('utf-8', 'replace')) or {}
    except Exception:
        return {}
def _rd_txt(v):
    return str(v or '').strip()
def _rd_data_br(v):
    """Vira DD/MM/AAAA. Devolve '' se o valor nao for uma data."""
    import re as _re
    s = _rd_txt(v)[:10]
    m = _re.match(r'^(\d{4})-(\d{2})-(\d{2})$', s)
    if m:
        return '%s/%s/%s' % (m.group(3), m.group(2), m.group(1))
    return s if _re.match(r'^\d{2}/\d{2}/\d{4}$', s) else ''
def _rd_resumo(d):
    """Do que o RD devolve, so o que a fila precisa mostrar.

    O nome do campo da data nao e fixo entre contas, entao procuramos pelo
    ROTULO: o primeiro campo personalizado que fale de agendamento e tenha
    cara de data. Nao achando, a coluna fica vazia — nunca inventa.
    """
    vazio = {'resp_atual': '', 'unidade': '', 'etapa': '', 'funil': '', 'agendado': ''}
    if not isinstance(d, dict):
        return vazio
    out = dict(vazio)
    dono = d.get('user') or d.get('owner') or {}
    if isinstance(dono, dict):
        out['resp_atual'] = _rd_txt(dono.get('name'))[:200]
    etapa = d.get('deal_stage') or {}
    if isinstance(etapa, dict):
        out['etapa'] = _rd_txt(etapa.get('name'))[:120]
        funil = etapa.get('deal_pipeline') or {}
        if isinstance(funil, dict):
            out['funil'] = _rd_txt(funil.get('name'))[:120]
    if not out['funil']:
        funil = d.get('deal_pipeline') or {}
        if isinstance(funil, dict):
            out['funil'] = _rd_txt(funil.get('name'))[:120]
    for c in (d.get('deal_custom_fields') or []):
        if not isinstance(c, dict):
            continue
        meta = c.get('custom_field') if isinstance(c.get('custom_field'), dict) else {}
        rotulo = _rd_txt(meta.get('label') or c.get('label')).lower()
        valor = c.get('value')
        if isinstance(valor, list):
            valor = ', '.join(_rd_txt(x) for x in valor if _rd_txt(x))
        valor = _rd_txt(valor)
        if not rotulo or not valor:
            continue
        if not out['agendado'] and 'agenda' in rotulo:
            out['agendado'] = _rd_data_br(valor)
        if not out['unidade'] and 'unidade' in rotulo:
            out['unidade'] = valor[:100]
    return out
def _enriquece_do_rd(itens, token):
    """Completa com o RD o que a extensao deixou em branco.

    So os PENDENTES. Nos ja resolvidos o RD responderia o dono novo, e a
    coluna "de" passaria a mentir sobre o que aconteceu naquele dia.
    """
    if not token or not itens:
        return
    agora = time.time()
    if len(_RD_CACHE) > 2000:
        _RD_CACHE.clear()
    faltam, vistos = [], set()
    for i in itens:
        if i.get('status') != 'pendente':
            continue
        did = _rd_txt(i.get('deal_id'))
        if not did or did in vistos:
            continue
        vistos.add(did)
        guardado = _RD_CACHE.get(did)
        if not guardado or (agora - guardado[0]) >= _RD_CACHE_SEG:
            faltam.append(did)
    lote = faltam[:_RD_MAX]
    if lote:
        def _busca(x):
            return _rd_resumo(_rd_deal(x, token))
        with ThreadPoolExecutor(max_workers=6) as pool:
            for did, dados in zip(lote, pool.map(_busca, lote)):
                _RD_CACHE[did] = (agora, dados)
    for i in itens:
        if i.get('status') != 'pendente':
            continue
        guardado = _RD_CACHE.get(_rd_txt(i.get('deal_id')))
        if not guardado:
            continue
        rd = guardado[1] or {}
        i['agendado'] = rd.get('agendado') or ''
        # o que a extensao mandou tem preferencia; o RD so preenche o vazio
        for campo in ('resp_atual', 'unidade', 'etapa', 'funil'):
            if not _rd_txt(i.get(campo)) and rd.get(campo):
                i[campo] = rd[campo]
def _rd_dono_de(d):
    """Acha nome/e-mail/empresa na resposta do RD, mesmo se vier aninhada.

    A doc diz que vem no primeiro nivel, mas conta diferente pode devolver
    dentro de "user" ou "data". Procurar nos tres custa nada e evita dizer
    "nao sei de quem e" quando o dado estava ali.
    """
    if not isinstance(d, dict):
        return {}
    for n in (d, d.get('user'), d.get('data'), d.get('token')):
        if isinstance(n, dict) and (n.get('name') or n.get('email')):
            return {'nome':  str(n.get('name') or '').strip(),
                    'email': str(n.get('email') or '').strip(),
                    'org':   str(n.get('organization') or n.get('account') or '').strip()}
    return {}

def _rd_testa_token(token):
    """Confere o token contra o RD ANTES de guardar.

    Devolve (ok, motivo, dono). Em 'dono' vem quem e o dono do token no RD.
    Quando o nome nao vem, 'dono' traz um '_diag' dizendo POR QUE nao veio —
    sem isso a tela so sabe dizer "nao sei", e ninguem consegue consertar.
    """
    def _limpo(txt):
        # o corpo da resposta nunca deve ecoar o token de volta para a tela
        return str(txt or '').replace(token, '***')[:140]

    st, corpo = _rd_get('token/check', token)
    if 200 <= st < 300:
        try:
            d = _json.loads(corpo or '{}')
        except Exception:
            d = {}
        dono = _rd_dono_de(d)
        if dono.get('nome') or dono.get('email'):
            return True, '', dono
        return True, '', {'_diag': 'o RD respondeu 200 sem nome: ' + _limpo(corpo)}
    if st in (401, 403):
        return False, 'O RD recusou esse token (%s). Confira se copiou inteiro.' % st, {}
    if st == 0:
        return False, 'Nao consegui falar com o RD: %s' % _limpo(corpo), {}
    # O endpoint de conferencia pode nao existir nessa conta: cai no /users,
    # que e o mesmo que a extensao usa. Por esse caminho nao da para saber
    # o nome do dono — a tela diz isso, e diz o motivo.
    diag = 'o /token/check respondeu %s' % st
    st2, corpo2 = _rd_get('users', token)
    if 200 <= st2 < 300:
        return True, '', {'_diag': diag}
    if st2 in (401, 403):
        return False, 'O RD recusou esse token (%s). Confira se copiou inteiro.' % st2, {}
    return False, 'O RD respondeu %s ao conferir o token.' % st2, {}

def _rd_troca_responsavel(deal_id, user_id, token):
    """Troca o responsavel da negociacao no RD, com o token de quem aprovou.

    O user_id e o do RD, do jeito que a extensao mandou — aqui nao ha de-para.
    Como o token e pessoal, o RD registra a LIDER como autora da troca e
    aplica as permissoes dela.

    Nunca levanta erro: o que der errado vira texto, aparece na tela e fica
    gravado no pedido. Clicar e nao saber o que aconteceu e pior que o erro.
    """
    if not str(token or '').strip():
        return False, 'Voce ainda nao cadastrou seu token do RD.'
    if not str(deal_id or '').strip():
        return False, 'Pedido sem o ID da negociacao.'
    if not str(user_id or '').strip():
        return False, 'Pedido sem o ID do usuario no RD.'
    url = (RD_API + 'deals/' + quote(str(deal_id).strip(), safe='')
           + '?token=' + quote(str(token).strip(), safe=''))
    corpo = _json.dumps({'deal': {'user_id': str(user_id).strip()}}).encode('utf-8')
    req = urllib.request.Request(url, data=corpo, method='PUT',
                                 headers={'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            if 200 <= r.status < 300:
                return True, ''
            return False, 'RD respondeu %s.' % r.status
    except urllib.error.HTTPError as e:
        try:
            detalhe = e.read().decode('utf-8', 'replace')[:300]
        except Exception:
            detalhe = ''
        if e.code in (401, 403):
            return False, ('Seu token nao tem permissao para esta negociacao '
                           '(%s). %s' % (e.code, detalhe)).strip()
        return False, ('RD respondeu %s. %s' % (e.code, detalhe)).strip()
    except Exception as e:
        return False, 'Nao consegui falar com o RD: %s' % e

# ── Token pessoal de cada lider ──────────────────────────────────────────────
# Cada uma cadastra o SEU token do RD. O valor nunca volta para a tela, nem
# para a dona: a rota de leitura devolve so "configurado sim/nao" e as datas.
@app.route('/api/meu_rd_token', methods=['GET'])
@login_required
def api_meu_rd_token():
    dados = db.status_crm_token(session.get('user_id'))
    dados['cifra_ligada'] = db.cifra_ligada()
    return jsonify(dados)

@app.route('/api/meu_rd_token', methods=['POST'])
@limiter.limit("10 per minute")
@login_required
def api_salva_meu_rd_token():
    """Duas fases.

    Sem "confirmar", so pergunta ao RD de quem e o token e devolve o nome —
    nada e gravado. Com "confirmar", grava.

    E a lider quem diz "esse nome sou eu": o sistema nao tem como saber
    sozinho se o token que ela colou e o dela ou o de outra pessoa.
    """
    if not db.cifra_ligada():
        return _err('Servidor sem chave de cifra: defina FLASK_SECRET ou '
                    'TOKEN_KEY. Credencial em claro no banco, nao.', 503)
    dados = request.get_json(silent=True) or {}
    token = str(dados.get('token') or '').strip()
    if len(token) < 10:
        return _err('Cole o token inteiro.')
    ok, motivo, dono = _rd_testa_token(token)
    if not ok:
        return _err(motivo)
    if not dados.get('confirmar'):
        return jsonify({'confirmar': True, 'dono': dono})
    uid = session.get('user_id')
    if not db.set_crm_token(uid, token, dono.get('nome', ''),
                            dono.get('email', ''), dono.get('org', '')):
        return _err('Nao consegui guardar o token.', 500)
    return jsonify(db.status_crm_token(uid))

@app.route('/api/meu_rd_token', methods=['DELETE'])
@login_required
def api_apaga_meu_rd_token():
    db.delete_crm_token(session.get('user_id'))
    return jsonify({'ok': True})

@app.route('/troca-crm')
@login_required
def troca_crm_page():
    return render_template('troca_crm.html')

@app.route('/api/crm_trocas', methods=['GET'])
@login_required
def api_crm_trocas():
    status  = (request.args.get('status') or '').strip().lower()
    unidade = (request.args.get('unidade') or '').strip()
    desde = None
    try:
        dias = int(request.args.get('dias') or 0)
        if dias > 0:
            desde = (datetime.utcnow() - timedelta(days=min(dias, 365))).isoformat()
    except (TypeError, ValueError):
        desde = None
    if status not in ('pendente', 'feito', 'recusado', 'erro'):
        status = None
    meu = db.status_crm_token(session.get('user_id'))
    itens = db.get_crm_trocas(status=status, unidade=unidade or None, desde=desde)
    _enriquece_do_rd(itens, db.get_crm_token(session.get('user_id')))
    return jsonify({
        # "ligado" agora e por pessoa: quem tem token aprova de verdade.
        'rd_ligado':    bool(meu.get('configurado')) and db.cifra_ligada(),
        'cifra_ligada': db.cifra_ligada(),
        'meu_token':    meu,
        'unidades':     db.get_crm_unidades(),
        'pendentes':    db.count_crm_pendentes(),
        'itens':        itens,
    })
@app.route('/api/crm_trocas/pendentes', methods=['GET'])
@login_required
def api_crm_pendentes():
    """So o numero, para o contador da barra lateral."""
    return jsonify({'n': db.count_crm_pendentes()})

@app.route('/api/crm_trocas/<int:tid>/aprovar', methods=['POST'])
@login_required
def api_crm_aprovar(tid):
    t = db.get_crm_troca(tid)
    if not t:
        return _err('Pedido não encontrado.', 404)
    if t['status'] == 'feito':
        return jsonify(t)
    quem  = session.get('username') or ''
    uid   = session.get('user_id')
    token = db.get_crm_token(uid) if uid else None
    if not token:
        # Sem token pessoal o Connecting nao fala com o RD: so registra que
        # foi resolvido, e a troca continua sendo na mao.
        return jsonify(db.resolve_crm_troca(tid, 'feito', quem))
    ok, motivo = _rd_troca_responsavel(t['deal_id'], t['resp_novo_id'], token)
    if ok:
        db.marca_uso_crm_token(uid)
        return jsonify(db.resolve_crm_troca(tid, 'feito', quem))
    return jsonify(db.resolve_crm_troca(tid, 'erro', quem, motivo))
@app.route('/api/crm_trocas/<int:tid>/recusar', methods=['POST'])
@login_required
def api_crm_recusar(tid):
    t = db.resolve_crm_troca(tid, 'recusado', session.get('username') or '')
    if not t:
        return _err('Pedido não encontrado.', 404)
    return jsonify(t)

@app.route('/api/externo/troca-crm', methods=['POST'])
@limiter.limit("120 per minute")
def api_ext_troca_crm():
    """A extensao chama aqui, do service worker, com a X-API-Key da EXTN_API_KEY."""
    if not _extn_auth_ok():
        return jsonify({'error': 'unauthorized'}), 401
    dados = request.get_json(silent=True) or {}
    if not str(dados.get('deal_id') or '').strip():
        return jsonify({'error': 'deal_id obrigatorio'}), 400
    if not str(dados.get('solicitante') or '').strip():
        return jsonify({'error': 'solicitante obrigatorio'}), 400
    novo, duplicado = db.create_crm_troca(dados)
    if not novo:
        return jsonify({'error': 'nao consegui gravar o pedido'}), 500
    if duplicado:
        # Nao e erro: o pedido dele ja estava na fila. A extensao trata 409
        # como aviso, nao como falha.
        return jsonify({'ok': True, 'id': novo['id'], 'duplicado': True}), 409
    return jsonify({'ok': True, 'id': novo['id']}), 201
@app.route('/api/externo/minhas-trocas', methods=['GET'])
@limiter.limit("60 per minute")
def api_ext_minhas_trocas():
    """A extensao pergunta o andamento dos pedidos DAQUELE operador.

    A chave sozinha nao varre a fila: sem e-mail nao devolve nada, e com
    e-mail devolve so os pedidos daquele e-mail. Quem decide continua sendo
    a lider, na aba Troca CRM — isto aqui so conta o que ja foi decidido.
    """
    if not _extn_auth_ok():
        return jsonify({'error': 'unauthorized'}), 401
    email = (request.args.get('email') or '').strip().lower()
    if not email:
        return jsonify({'error': 'email obrigatorio'}), 400
    return jsonify({'ok': True,
                    'trocas': db.get_crm_trocas_do_solicitante(email, 30)})
# ── Indicacoes (vindas da extensao, aprovadas pela lider) ────────────────────
# A operadora preenche a indicacao na extensao e ela cai aqui, parada. So
# quando uma lider aprova e que a negociacao nasce no RD, com o token DELA —
# o mesmo da Troca CRM. Ate la nada vai para o CRM.
RD_APP_DEAL = 'https://crm.rdstation.com/app/deals/'

def _rd_envia(metodo, caminho, corpo, token, timeout=20):
    """Chamada na API do RD. Devolve (status, texto). Nunca levanta erro e
    nunca devolve o token, nem dentro de mensagem de erro."""
    tk = str(token or '').strip()
    url = (RD_API + caminho + ('&' if '?' in caminho else '?')
           + 'token=' + quote(tk, safe=''))
    dados = None if corpo is None else _json.dumps(corpo).encode('utf-8')
    req = urllib.request.Request(url, data=dados, method=metodo, headers={
        'Content-Type': 'application/json', 'Accept': 'application/json'})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            st, txt = r.status, r.read(300000).decode('utf-8', 'replace')
    except urllib.error.HTTPError as e:
        try:
            st, txt = e.code, e.read(2000).decode('utf-8', 'replace')
        except Exception:
            st, txt = e.code, ''
    except Exception as e:
        st, txt = 0, str(e)
    if tk:
        txt = txt.replace(tk, '***')
    return st, txt

def _rd_formatos_tel(numero):
    """Os jeitos que o RD pode ter guardado o numero (com/sem 55, com/sem 9)."""
    import re as _re
    d = _re.sub(r'\D', '', str(numero or ''))
    if not d:
        return []
    sem55 = d[2:] if d.startswith('55') and len(d) >= 12 else d
    ddd, resto = sem55[:2], sem55[2:]
    sem9 = resto[1:] if len(resto) == 9 and resto[0] == '9' else resto
    com9 = '9' + resto if len(resto) == 8 else resto
    out = []
    for b in (ddd + resto, ddd + sem9, ddd + com9):
        for x in (b, '55' + b):
            if x not in out:
                out.append(x)
    return out

def _rd_recem_criada(nome, token):
    """O RD as vezes responde 4xx DEPOIS de ter criado. Antes de repetir o
    envio, pergunta se a negociacao ja nasceu (mesmo nome, ultimos 3 min)."""
    from datetime import timezone
    limpo = str(nome or '').strip()
    if not limpo:
        return ''
    st, txt = _rd_envia('GET', 'deals?name=' + quote(limpo, safe='') + '&limit=20',
                        None, token, timeout=12)
    if not (200 <= st < 300):
        return ''
    try:
        d = _json.loads(txt or '{}')
    except Exception:
        return ''
    lista = d.get('deals') if isinstance(d, dict) else (d if isinstance(d, list) else [])
    agora = datetime.now(timezone.utc)
    for x in (lista or []):
        if not isinstance(x, dict) or str(x.get('name') or '').strip() != limpo:
            continue
        try:
            quando = datetime.fromisoformat(str(x.get('created_at') or '').replace('Z', '+00:00'))
            if quando.tzinfo is None:
                quando = quando.replace(tzinfo=timezone.utc)
        except Exception:
            continue
        if (agora - quando).total_seconds() < 180:
            return str(x.get('id') or x.get('_id') or '')
    return ''

def _rd_cria_indicacao(p, token):
    """Cria a negociacao no RD do mesmo jeito que a extensao criava.

    p e o pacote que a extensao mandou (nome, etapaId, userId, fonteId,
    telefone, campos...). Devolve (ok, deal_id, texto). Quando ok, o texto
    e um aviso do que nao entrou (anotacao, parentesco); quando nao, o erro.
    """
    if not str(token or '').strip():
        return False, '', 'Você ainda não cadastrou seu token do RD (aba Troca CRM).'
    if not isinstance(p, dict) or not p.get('etapaId') or not str(p.get('nome') or '').strip():
        return False, '', 'Indicação sem etapa ou sem nome: peça para a operadora enviar de novo.'
    nome = str(p.get('nome')).strip()
    deal = {'name': nome, 'deal_stage_id': p.get('etapaId'),
            'deal_custom_fields': p.get('camposPersonalizados') or []}
    if p.get('userId'):
        deal['user_id'] = p.get('userId')
    cf_contato = [x for x in (p.get('camposContato') or [])
                  if isinstance(x, dict) and x.get('custom_field_id') and x.get('value')]
    contato = {'name': str(p.get('contatoNome') or nome).strip(),
               'phones': ([{'phone': p.get('telefone'), 'type': 'cellphone'}]
                          if p.get('telefone') else [])}
    if cf_contato:
        contato['contact_custom_fields'] = cf_contato
    if p.get('contatoCargo'):
        contato['title'] = p.get('contatoCargo')
    if p.get('contatoEmail'):
        contato['emails'] = [{'email': p.get('contatoEmail')}]
    corpo = {'deal': deal, 'contacts': [contato]}
    if p.get('fonteId'):
        corpo['deal_source'] = {'_id': p.get('fonteId')}

    st, txt = _rd_envia('POST', 'deals', corpo, token)
    deal_id, aviso = '', []

    def recusou_sem_criar():
        nonlocal deal_id
        if 200 <= st < 300 or not (400 <= st < 500):
            return False
        deal_id = _rd_recem_criada(nome, token)
        if deal_id:
            aviso.append('O RD reclamou mas criou: ' + (txt or '')[:200])
        return not deal_id

    # Formato antigo, com os campos personalizados fora de "deal".
    if recusou_sem_criar():
        d2 = dict(deal)
        cps = d2.pop('deal_custom_fields', [])
        st2, txt2 = _rd_envia('POST', 'deals', dict(corpo, deal=d2, deal_custom_fields=cps), token)
        if 200 <= st2 < 300:
            st, txt = st2, txt2
    # Ultima tentativa: sem o e-mail. Melhor criar sem ele do que nao criar.
    if contato.get('emails') and recusou_sem_criar():
        c3 = dict(contato)
        c3.pop('emails', None)
        st3, txt3 = _rd_envia('POST', 'deals', dict(corpo, contacts=[c3]), token)
        if 200 <= st3 < 300:
            st, txt = st3, txt3
            aviso.append('O RD recusou o e-mail; criei sem ele.')

    if not deal_id:
        if not (200 <= st < 300):
            if st in (401, 403):
                return False, '', ('Seu token não tem permissão para criar esta '
                                   'negociação (%s). %s' % (st, (txt or '')[:250])).strip()
            if st == 0:
                return False, '', 'Não consegui falar com o RD: %s' % (txt or '')[:200]
            return False, '', ('RD respondeu %s. %s' % (st, (txt or '')[:300])).strip()
        try:
            r = _json.loads(txt or '{}')
            deal_id = str(r.get('id') or r.get('_id') or '') if isinstance(r, dict) else ''
        except Exception:
            deal_id = ''
        if not deal_id:
            deal_id = _rd_recem_criada(nome, token)
        if not deal_id:
            return False, '', 'O RD aceitou mas não devolveu o id da negociação. Confira no RD antes de tentar de novo.'

    # A conversa vai como anotacao, para cair no Historico do RD.
    partes = []
    if p.get('grauParentesco'):
        partes.append('Grau de parentesco: %s.' % p.get('grauParentesco'))
    v = p.get('vinculo')
    if isinstance(v, dict) and v.get('nome') and v.get('tipo'):
        partes.append('Outra pessoa no mesmo número: %s — %s%s%s.' % (
            v.get('nome'), str(v.get('tipo')).lower(),
            (' (%s)' % v['grau']) if v.get('grau') else '',
            (' de %s' % v['titular']) if v.get('titular') else ''))
    if str(p.get('conversa') or '').strip():
        partes.append(str(p.get('conversa')).strip())
    if partes:
        act = {'deal_id': deal_id, 'text': '\n\n'.join(partes)[:20000]}
        if p.get('userId'):
            act['user_id'] = p.get('userId')
        sa, ta = _rd_envia('POST', 'activities', {'activity': act}, token)
        if not (200 <= sa < 300):
            aviso.append('Anotação recusada (%s): %s' % (sa, (ta or '')[:160]))

    # Campos da ficha do contato (ex.: Grau de Parentesco): grava direto nela.
    if cf_contato and p.get('telefone'):
        cid = ''
        for tel in _rd_formatos_tel(p.get('telefone')):
            sc, tc = _rd_envia('GET', 'contacts?phone=' + quote(tel, safe='') + '&limit=5',
                               None, token, timeout=12)
            if 200 <= sc < 300:
                try:
                    lst = (_json.loads(tc or '{}') or {}).get('contacts') or []
                except Exception:
                    lst = []
                if lst:
                    cid = str(lst[0].get('id') or lst[0].get('_id') or '')
                    break
        if cid:
            sp, tp = _rd_envia('PUT', 'contacts/' + quote(cid, safe=''),
                               {'contact': {'contact_custom_fields': cf_contato}}, token)
            if not (200 <= sp < 300):
                aviso.append('Ficha do contato recusou (%s): %s' % (sp, (tp or '')[:160]))
        else:
            aviso.append('Contato não encontrado para gravar o parentesco.')
    return True, deal_id, ' '.join(aviso)

def _ind_permitido():
    """Mesma chave da Troca CRM. As rotas /api ficam abertas no guarda geral,
    mas aqui tem conversa de cliente: fecha tambem."""
    return _pode_tela('crm')

@app.route('/indicacoes')
@login_required
def indicacoes_page():
    return render_template('indicacoes.html')

@app.route('/api/indicacoes', methods=['GET'])
@login_required
def api_indicacoes():
    if not _ind_permitido():
        return _err('Sem permissao para esta tela.', 403)
    try:
        ano = int(request.args.get('ano') or datetime.utcnow().year)
    except (TypeError, ValueError):
        ano = datetime.utcnow().year
    ano = max(2020, min(ano, 2100))
    # Grava em UTC; a tela filtra pela hora local. Um dia de folga nas pontas
    # para nao perder quem mandou na virada do ano.
    desde = '%d-12-31' % (ano - 1)
    ate = '%d-01-02' % (ano + 1)
    meu = db.status_crm_token(session.get('user_id'))
    return jsonify({
        'ano':          ano,
        'itens':        db.get_indicacoes(desde=desde, ate=ate),
        'pendentes':    db.count_indicacoes_pendentes(),
        'rd_ligado':    bool(meu.get('configurado')) and db.cifra_ligada(),
        'meu_token':    meu,
    })

@app.route('/api/indicacoes/pendentes', methods=['GET'])
@login_required
def api_indicacoes_pendentes():
    """So o numero, para o contador da barra lateral."""
    if not _ind_permitido():
        return jsonify({'n': 0})
    return jsonify({'n': db.count_indicacoes_pendentes()})

@app.route('/api/indicacoes/<int:iid>', methods=['GET'])
@login_required
def api_indicacao(iid):
    if not _ind_permitido():
        return _err('Sem permissao para esta tela.', 403)
    i = db.get_indicacao(iid)
    if not i:
        return _err('Indicação não encontrada.', 404)
    i.pop('rd_payload', None)        # ids do RD nao interessam a tela
    return jsonify(i)

@app.route('/api/indicacoes/<int:iid>/aprovar', methods=['POST'])
@limiter.limit("30 per minute")
@login_required
def api_indicacao_aprovar(iid):
    if not _ind_permitido():
        return _err('Sem permissao para esta tela.', 403)
    uid = session.get('user_id')
    quem = session.get('username') or ''
    token = db.get_crm_token(uid) if uid else None
    if not token:
        return _err('Cadastre seu token do RD (aba Troca CRM) para aprovar: '
                    'é com ele que a negociação nasce no RD.', 400)
    i, motivo = db.trava_indicacao(iid, quem)
    if not i:
        return _err('Indicação não encontrada.', 404)
    if motivo == 'processando':
        return _err('Outra líder está aprovando esta indicação agora.', 409)
    if motivo in ('aprovada', 'recusada'):
        i.pop('resumo', None)
        i.pop('rd_payload', None)
        return jsonify(i)
    try:
        ok, deal_id, texto = _rd_cria_indicacao(i.get('rd_payload') or {}, token)
    except Exception as e:
        ok, deal_id, texto = False, '', 'Erro inesperado ao falar com o RD: %s' % e
    if ok:
        db.marca_uso_crm_token(uid)
        return jsonify(db.resolve_indicacao(iid, 'aprovada', quem, erro=texto,
                                            rd_deal_id=deal_id,
                                            rd_deal_url=RD_APP_DEAL + str(deal_id)))
    return jsonify(db.resolve_indicacao(iid, 'erro', quem, erro=texto))

@app.route('/api/indicacoes/<int:iid>/recusar', methods=['POST'])
@login_required
def api_indicacao_recusar(iid):
    if not _ind_permitido():
        return _err('Sem permissao para esta tela.', 403)
    dados = request.get_json(silent=True) or {}
    motivo = str(dados.get('motivo') or '').strip()
    if not motivo:
        return _err('Escreva o motivo: a operadora vê na extensão.')
    i = db.resolve_indicacao(iid, 'recusada', session.get('username') or '', motivo=motivo)
    if not i:
        return _err('Indicação não encontrada.', 404)
    if i.get('status') == 'processando':
        return _err('Outra líder está aprovando esta indicação agora.', 409)
    return jsonify(i)

@app.route('/api/externo/indicacao', methods=['POST'])
@limiter.limit("60 per minute")
def api_ext_indicacao():
    """A extensao manda a indicacao aqui (X-API-Key = EXTN_API_KEY).

    Vem o que a operadora preencheu, em texto para a lider ler, e o pacote
    com os ids do RD, que so e usado quando a lider aprovar.
    """
    if not _extn_auth_ok():
        return jsonify({'error': 'unauthorized'}), 401
    if (request.content_length or 0) > 400000:
        return jsonify({'error': 'indicacao grande demais'}), 413
    import re as _re
    d = request.get_json(silent=True) or {}
    ind = d.get('indicado') if isinstance(d.get('indicado'), dict) else {}
    pac = d.get('payload') if isinstance(d.get('payload'), dict) else {}
    pac = {k: v for k, v in pac.items() if k != 'telemetria'}

    def _t(v, tam):
        return str(v or '').strip()[:tam]
    tel = _re.sub(r'\D', '', str(ind.get('telefone') or pac.get('telefone') or ''))[:20]
    nome = _t(ind.get('nome') or pac.get('nome'), 300)
    if not _t(d.get('operadora'), 200):
        return jsonify({'error': 'operadora obrigatoria'}), 400
    if not nome:
        return jsonify({'error': 'nome do indicado obrigatorio'}), 400
    if len(tel) < 10:
        return jsonify({'error': 'telefone do indicado obrigatorio'}), 400
    if not _t(ind.get('grau'), 60):
        return jsonify({'error': 'grau de parentesco obrigatorio'}), 400
    if not pac.get('etapaId'):
        return jsonify({'error': 'etapa obrigatoria'}), 400
    pac['nome'] = nome                      # o nome da negociacao e o do indicado
    campos = []
    for c in (d.get('campos') or [])[:60]:
        if isinstance(c, dict) and _t(c.get('rotulo'), 120) and _t(c.get('valor'), 1000):
            campos.append({'rotulo': _t(c.get('rotulo'), 120), 'valor': _t(c.get('valor'), 1000)})
    novo, duplicado = db.create_indicacao(dict(
        operadora         = _t(d.get('operadora'), 200),
        operadora_email   = _t(d.get('operadora_email'), 200).lower(),
        unidade           = _t(d.get('unidade'), 100),
        indicante_deal_id = _t(d.get('indicante_deal_id'), 60),
        indicante_nome    = _t(d.get('indicante_nome'), 300),
        indicado_nome     = nome,
        indicado_telefone = tel,
        indicado_cargo    = _t(ind.get('cargo'), 200),
        indicado_email    = _t(ind.get('email'), 200),
        grau_parentesco   = _t(ind.get('grau'), 60),
        fonte             = _t(d.get('fonte'), 120),
        funil             = _t(d.get('funil'), 120),
        etapa             = _t(d.get('etapa'), 120),
        responsavel       = _t(d.get('responsavel'), 200),
        campos            = campos,
        resumo            = str(d.get('resumo') or pac.get('conversa') or '')[:60000],
        rd_payload        = pac,
        status            = 'pendente',
    ))
    if not novo:
        return jsonify({'error': 'nao consegui gravar a indicacao'}), 500
    if duplicado:
        # Nao e erro: esse telefone ja tem indicacao esperando a lider.
        return jsonify({'ok': True, 'id': novo['id'], 'duplicado': True}), 409
    return jsonify({'ok': True, 'id': novo['id']}), 201

@app.route('/api/externo/minhas-indicacoes', methods=['GET'])
@limiter.limit("60 per minute")
def api_ext_minhas_indicacoes():
    """O andamento das indicacoes DAQUELA operadora. Sem e-mail, nada."""
    if not _extn_auth_ok():
        return jsonify({'error': 'unauthorized'}), 401
    email = (request.args.get('email') or '').strip().lower()
    if not email:
        return jsonify({'error': 'email obrigatorio'}), 400
    return jsonify({'ok': True,
                    'indicacoes': db.get_indicacoes_da_operadora(email, 30)})
# ── Historico: quem mudou o que, e quando ────────────────────────────────────
# Cada salvamento compara o dia ANTES e DEPOIS e grava so o que mudou, campo a
# campo, com o usuario e a hora. Em vez de mexer em cada rota, embrulha as
# quatro funcoes do banco que todas elas usam para gravar: assim nenhuma tela
# fica de fora, nem as que ainda nao existem. O historico nunca derruba um
# salvamento: se ele falhar, o dado ja esta gravado e a tela segue.
from flask import has_request_context
import uuid as _uuid

HIST_CAMPOS = {
    'ag': 'AGENDAM.', 'ex': 'EXAMES', 'pa': 'PATOL.', 'du': 'DUPLIC.',
    'ue': 'UNID. ERR.', 'ca': 'CANC. DIA ANT.', 'ge': 'GEST./LACT.',
    'na': 'NÃO AGEND.', 'inclusao': 'INCLUSÃO', 'leader': 'LÍDER',
    'leads': 'LEADS', 'ags': 'AGS', 'meta_agend': 'META AGEND MÊS',
    'meta_comp': 'META COMP MÊS', 'meta_comp_dia': 'META COMP DIA',
    'meta_dia': 'META AGEND DIA', 'meta_hora': 'META AGEND HORA',
    'meta_conv': 'META CONV.', 'q': 'QTD', 'siglas': 'SIGLA',
    'data_alvo': 'AGENDADO PARA',
}
HIST_MAX = 300          # teto de linhas por salvamento


def _hist_quem():
    if not has_request_context():
        return 'sistema'
    return session.get('username') or 'sem login'


def _hist_aba(unit):
    if unit == ACOMP_UNIT:
        aba = 'Acompanhamento Unidades'
    elif unit == FECH_UNIT:
        aba = 'Fechamento'
    elif unit == LEADSAG_UNIT:
        aba = 'Leads Recebidos'
    elif unit == LEADSHH_UNIT:
        aba = 'Leads HxH'
    elif unit.startswith(LEADS_PREFIX):
        aba = 'Leads · ' + unit[len(LEADS_PREFIX):]
    elif unit.startswith(INCL_PREFIX):
        aba = 'Inclusões · ' + unit[len(INCL_PREFIX):]
    else:
        aba = 'Hora a Hora · ' + unit
    # o que o Fechamento escreve nas outras telas aparece marcado como dele
    if (has_request_context() and request.path.startswith('/api/fechamento')
            and unit != FECH_UNIT):
        aba += ' (via Fechamento)'
    return aba


def _hist_val(v):
    """Vazio, nulo e zero sao a mesma coisa para o historico."""
    if v is None:
        return ''
    if isinstance(v, bool):
        return 'sim' if v else 'não'
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    s = str(v).strip()
    return '' if s in ('0', '0.0', 'None') else s[:300]


def _hist_campo(caminho):
    partes = []
    for p in caminho:
        if p in HIST_CAMPOS:
            partes.append(HIST_CAMPOS[p])
        elif p == 'slots':
            continue
        else:
            rot = next((s['label'] for s in TIME_SLOTS if s['key'] == p), None)
            partes.append(rot or str(p).upper())
    return ' · '.join(partes)


def _hist_achata(v, caminho, out):
    if isinstance(v, dict):
        for k, x in v.items():
            _hist_achata(x, caminho + (str(k),), out)
    elif isinstance(v, list):
        for k, x in _hist_lista(v).items():
            _hist_achata(x, caminho + (k,), out)
    else:
        out[caminho] = _hist_val(v)


def _hist_lista(lista):
    """Lista de linhas -> {nome da linha: linha sem os campos de nome}."""
    out = {}
    for i, r in enumerate(lista or []):
        if not isinstance(r, dict):
            chave, resto = '#%d' % (i + 1), r
        else:
            nome = ' '.join(str(r.get('name') or '').split())
            un, bai = r.get('unidade') or '', r.get('bairro') or ''
            if nome:
                chave, tira = nome, ('name',)
            elif un or bai:
                chave = un if (not bai or bai == un) else '%s · %s' % (un, bai)
                tira = ('unidade', 'bairro')
            elif r.get('local'):
                chave = ' · '.join(x for x in (str(r.get('local') or ''),
                        str(r.get('nome') or r.get('agencia') or '')) if x)
                tira = ('local', 'nome', 'agencia')
            elif r.get('nome') or r.get('rot') or r.get('titulo'):
                chave = str(r.get('nome') or r.get('rot') or r.get('titulo'))
                tira = ('nome', 'rot', 'titulo')
            elif len(lista) == 1:
                chave, tira = '', ()
            else:
                chave, tira = '#%d' % (i + 1), ()
            resto = {k: x for k, x in r.items() if k not in tira}
        base, n = chave, 2
        while chave in out:                 # mesmo nome duas vezes no dia
            chave = '%s (%d)' % (base, n)
            n += 1
        out[chave] = resto
    return out


def _hist_compara(antes, depois):
    """Duas listas de linhas -> [(linha, campo, de, para)]."""
    a, d = _hist_lista(antes), _hist_lista(depois)
    saida = []
    for chave in list(a.keys()) + [k for k in d.keys() if k not in a]:
        pa, pd = {}, {}
        if chave in a:
            _hist_achata(a[chave], (), pa)
        if chave in d:
            _hist_achata(d[chave], (), pd)
        if chave in a and chave not in d:
            saida.append((chave, '(linha removida)', '', ''))
        for cam in list(pa.keys()) + [k for k in pd.keys() if k not in pa]:
            de, para = pa.get(cam, ''), pd.get(cam, '')
            if de != para:
                saida.append((chave, _hist_campo(cam) or 'valor', de, para))
    return saida


def _hist_lote():
    """Um salvamento = um lote. Tudo o que a mesma requisicao grava (o
    Fechamento grava em tres telas de uma vez) fica no mesmo lote."""
    if not has_request_context():
        return _uuid.uuid4().hex
    if not getattr(g, '_hist_lote', None):
        g._hist_lote = _uuid.uuid4().hex
    return g._hist_lote


def _hist_acao(campo, de, para):
    if campo == '(dia limpo)':
        return 'LIMPOU'
    if campo == '(linha removida)':
        return 'APAGOU'
    if de == '' and para != '':
        return 'CRIOU'
    if de != '' and para == '':
        return 'APAGOU'
    return 'ALTEROU'


def _hist_grava(aba, data_ref, mudancas, resumo=('', '')):
    if not mudancas:
        return
    quem = _hist_quem()
    rota = (request.method + ' ' + request.path) if has_request_context() else ''
    lote = _hist_lote()
    itens = [{'usuario': quem[:120], 'aba': aba[:120], 'data_ref': data_ref[:20],
              'linha': str(l)[:200], 'campo': str(c)[:200],
              'de': de, 'para': para, 'rota': rota[:200], 'lote': lote,
              'acao': _hist_acao(c, de, para),
              'resumo_de': resumo[0], 'resumo_para': resumo[1]}
             for l, c, de, para in mudancas[:HIST_MAX]]
    if len(mudancas) > HIST_MAX:
        itens.append(dict(itens[-1], linha='', campo='(mais %d alterações)'
                          % (len(mudancas) - HIST_MAX), de='', para='',
                          acao='ALTEROU'))
    db.registra_historico(itens)


def _hist_n(v):
    try:
        return int(float(v or 0))
    except (TypeError, ValueError):
        return 0


def _hist_fmt(pares):
    """[('AGS', 120)] -> 'AGS 120' ; varios separados por ' · '."""
    return ' · '.join('%s %s' % (r, '{:,}'.format(n).replace(',', '.'))
                      for r, n in pares)


def _hist_total(unit, rows):
    """O total do dia daquela tela, para mostrar 'antes -> depois'."""
    rows = [r for r in (rows or []) if isinstance(r, dict)]
    try:
        if unit == ACOMP_UNIT:
            return _hist_fmt([('AGENDAM.', sum(_hist_n(r.get('ag')) for r in rows)),
                              ('EXAMES', sum(_hist_n(r.get('ex')) for r in rows))])
        if unit == FECH_UNIT:
            d = rows[0] if rows else {}
            sig = sum(_hist_n(v) for v in (d.get('siglas') or {}).values())
            lds = sum(_hist_n(c.get('leads')) for u in (d.get('unidades') or [])
                      if isinstance(u, dict) for c in (u.get('canais') or [])
                      if isinstance(c, dict))
            return _hist_fmt([('SIGLAS', sig), ('LEADS', lds)])
        if unit == LEADSAG_UNIT:
            return _hist_fmt([('LEADS', sum(_hist_n(r.get('leads')) for r in rows)),
                              ('AGS', sum(_hist_n(r.get('ag')) for r in rows))])
        if unit == LEADSHH_UNIT:
            return _hist_fmt([('LEADS', sum(_hist_n((r.get('slots') or {}).get(s['key']))
                                            for r in rows for s in TIME_SLOTS))])
        if unit.startswith(INCL_PREFIX):
            return _hist_fmt([('INCLUSÕES', len([r for r in rows
                                                  if str(r.get('nome') or '').strip()]))])
        if unit.startswith(LEADS_PREFIX):
            return ''
        return _hist_fmt([('AGS', sum(
            sum(_hist_n((r.get('slots') or {}).get(s['key'])) for s in TIME_SLOTS)
            + _hist_n(r.get('inclusao'))
            for r in rows if str(r.get('name') or '').strip()))])
    except Exception:
        return ''


def _hist_antes(unit, date):
    try:
        return db.get_appointment(unit, date) or {}
    except Exception:
        return {}


_db_upsert_appointment     = db.upsert_appointment
_db_update_comparecimento  = db.update_comparecimento
_db_clear_appointment      = db.clear_appointment
_db_bulk_upsert_metas      = db.bulk_upsert_metas


def _upsert_com_historico(unit, date, leader, rows_list):
    antes = _hist_antes(unit, date)
    _db_upsert_appointment(unit, date, leader, rows_list)
    try:
        mud = _hist_compara(antes.get('rows') or [], rows_list or [])
        if _hist_val(antes.get('leader')) != _hist_val(leader):
            mud.insert(0, ('', 'LÍDER DO DIA', _hist_val(antes.get('leader')),
                           _hist_val(leader)))
        _hist_grava(_hist_aba(unit), date, mud,
                    (_hist_total(unit, antes.get('rows')), _hist_total(unit, rows_list)))
    except Exception as e:
        print('[historico] upsert:', e, flush=True)


def _comparecimento_com_historico(unit, date, comparecimento_data):
    antes = _hist_antes(unit, date).get('comparecimento_data') or {}
    _db_update_comparecimento(unit, date, comparecimento_data)
    try:
        def plano(cd):
            out = {}
            for k, v in (cd or {}).items():
                if k in ('__vendas__', '__punicoes__') and isinstance(v, dict):
                    rot = 'VENDAS' if k == '__vendas__' else 'PUNIÇÕES'
                    for nome, n in v.items():
                        out[(str(nome), rot)] = _hist_val(n)
                elif k == '__bairros__' and isinstance(v, dict):
                    for b, x in v.items():
                        sub = {}
                        _hist_achata(x, (), sub)
                        for cam, n in sub.items():
                            out[(str(b), 'BAIRRO · ' + _hist_campo(cam))] = n
                elif not (k.startswith('__') and k.endswith('__')):
                    out[(str(k), 'COMPARECIMENTO')] = _hist_val(v)
            return out
        pa, pd = plano(antes), plano(comparecimento_data)
        mud = [(l, c, pa.get((l, c), ''), pd.get((l, c), ''))
               for (l, c) in list(pa.keys()) + [k for k in pd if k not in pa]
               if pa.get((l, c), '') != pd.get((l, c), '')]
        def tot(cd):
            cd = cd or {}
            comp = sum(_hist_n(v) for k, v in cd.items()
                       if not (k.startswith('__') and k.endswith('__')))
            pun = sum(_hist_n(v) for v in (cd.get('__punicoes__') or {}).values())
            return _hist_fmt([('COMPARECIMENTOS', comp), ('PUNIÇÕES', pun)])
        _hist_grava('Comparecimento · ' + unit, date, mud,
                    (tot(antes), tot(comparecimento_data)))
    except Exception as e:
        print('[historico] comparecimento:', e, flush=True)


def _clear_com_historico(unit, date):
    antes = _hist_antes(unit, date)
    _db_clear_appointment(unit, date)
    try:
        n = len([r for r in (antes.get('rows') or []) if r])
        if n:
            _hist_grava(_hist_aba(unit), date,
                        [('', '(dia limpo)', '%d linha(s)' % n, '')],
                        (_hist_total(unit, antes.get('rows')), _hist_total(unit, [])))
    except Exception as e:
        print('[historico] limpar:', e, flush=True)


def _metas_com_historico(ano, mes, metas_list):
    try:
        antes = db.get_metas(ano, mes) or []
    except Exception:
        antes = []
    _db_bulk_upsert_metas(ano, mes, metas_list)
    try:
        # so as linhas enviadas: o cartao do painel manda uma unidade por vez,
        # e as outras nao foram "apagadas" por isso
        enviadas = [m for m in (metas_list or []) if isinstance(m, dict)]
        chaves = {(m.get('unidade') or '', m.get('bairro') or '') for m in enviadas}
        so_antes = [m for m in antes
                    if (m.get('unidade') or '', m.get('bairro') or '') in chaves]
        campos = ('unidade', 'bairro') + tuple(k for k in HIST_CAMPOS
                                               if k.startswith('meta_'))
        limpa = lambda l: [{k: m.get(k) for k in campos} for m in l]
        mud = [x for x in _hist_compara(limpa(so_antes), limpa(enviadas))
               if x[1] != '(linha removida)']
        _hist_grava('Metas', '%04d-%02d' % (int(ano), int(mes)), mud)
    except Exception as e:
        print('[historico] metas:', e, flush=True)


db.upsert_appointment    = _upsert_com_historico
db.update_comparecimento = _comparecimento_com_historico
db.clear_appointment     = _clear_com_historico
db.bulk_upsert_metas     = _metas_com_historico


@app.route('/configuracao/historico')
@admin_required
def historico_page():
    return render_template('historico.html')


@app.route('/api/historico', methods=['GET'])
@admin_required
def api_historico():
    """Filtro por ano, mes e dia. 'base' diz qual data: a da ALTERACAO (quando
    alguem salvou) ou o DIA LANCADO (o dia da planilha que foi mexido)."""
    a = request.args
    base = 'lancado' if (a.get('base') or '') == 'lancado' else 'alteracao'
    try:
        ano = int(a.get('ano') or datetime.now().year)
        mes = int(a.get('mes') or 0)
        dia = int(a.get('dia') or 0)
        if not (1900 <= ano <= 2999) or not (0 <= mes <= 12) or not (0 <= dia <= 31):
            raise ValueError
        if dia and not mes:
            raise ValueError
    except (TypeError, ValueError):
        return _err('Ano, mês ou dia inválido.')
    if base == 'alteracao':
        if dia:
            ini = fim = '%04d-%02d-%02d' % (ano, mes, dia)
        elif mes:
            import calendar
            ini = '%04d-%02d-01' % (ano, mes)
            fim = '%04d-%02d-%02d' % (ano, mes, calendar.monthrange(ano, mes)[1])
        else:
            ini, fim = '%04d-01-01' % ano, '%04d-12-31' % ano
        if not (_valid_date(ini) and _valid_date(fim)):
            return _err('Data inválida.')
        lancado = None
    else:
        ini = fim = None
        lancado = ('%04d' % ano) + ('-%02d' % mes if mes else '') + ('-%02d' % dia if dia else '')
    try:
        lim = max(20, min(1000, int(a.get('limite') or 200)))
    except ValueError:
        lim = 200
    return jsonify({
        'itens': db.get_historico(ini=ini, fim=fim, lancado=lancado,
                                  aba=(a.get('aba') or '').strip() or None,
                                  usuario=(a.get('usuario') or '').strip() or None,
                                  busca=(a.get('busca') or '').strip()[:100] or None,
                                  limite=lim),
        'opcoes': db.get_historico_opcoes(),
        'marcas': db.get_historico_marcas(ano, base),
        'limite': lim,
    })
# ── Historico de TODAS as telas ──────────────────────────────────────────────
# As quatro funcoes embrulhadas acima cobrem as planilhas (Hora a Hora,
# Fechamento, Leads, Inclusoes, Acompanhamento, Comparecimento e Metas). Tudo o
# mais que grava pelo /api/ (usuarios, funcionarios, confirmacao, unidades,
# flags, punicoes...) passa por aqui, no fim da requisicao: se deu certo e
# ninguem registrou nada, registra. Rota nova entra sozinha.
# Senha, token e o conteudo de indicacoes NUNCA vao para o historico.
import re as _re_hg

HG_TELAS = [   # prefixo da rota -> nome da tela no filtro "Tela"
    ('/api/users', 'Usuários'),
    ('/api/employees', 'Funcionários'),
    ('/api/confirmacoes', 'Confirmação'),
    ('/api/unidades', 'Unidades'),
    ('/api/bairros', 'Bairros'),
    ('/api/flags', 'Flags'),
    ('/api/ocorrencias', 'Ocorrências'),
    ('/api/punicoes_motivos', 'Motivos de Punição'),
    ('/api/punicoes', 'Punições'),
    ('/api/fontes', 'Fontes'),
    ('/api/lead_opcoes', 'Opções de Lead'),
    ('/api/atendentes', 'Atendentes'),
    ('/api/siglas', 'Siglas'),
    ('/api/meu_rd_token', 'Token RD'),
    ('/api/crm_trocas', 'Trocas CRM'),
    ('/api/indicacoes', 'Indicações'),
]
# ja tem historico proprio (as funcoes embrulhadas) ou nao e tela
HG_FORA = ('/api/appointments', '/api/leads', '/api/inclusoes', '/api/metas',
           '/api/acompanhamento', '/api/fechamento', '/api/leads_recebidos',
           '/api/leads_hxh', '/api/externo', '/api/historico')
HG_SEGREDO = _re_hg.compile(r'senha|password|token|secret|chave|key', _re_hg.I)
HG_ROTULO = {'data_str': 'DATA', 'name': 'NOME', 'nome': 'NOME',
             'username': 'USUÁRIO', 'role': 'PAPEL', 'unit': 'UNIDADE',
             'obs': 'OBSERVAÇÃO', 'observacao': 'OBSERVAÇÃO',
             'tv_mostrar': 'TV · MOSTRAR', 'tv_somar': 'TV · SOMAR',
             'agend_dia': 'AGENDA P/ DIA', 'permissoes': 'PERMISSÕES',
             'active': 'ATIVO', 'funcao': 'FUNÇÃO', 'password': 'SENHA'}


def _hg_casa(p, pre):
    return p == pre or p.startswith(pre + '/')


def _hg_tela(p):
    for pre, nome in HG_TELAS:
        if _hg_casa(p, pre):
            return nome
    seg = p.split('/')[2] if p.count('/') >= 2 else p
    return 'Outras telas · ' + seg.replace('_', ' ')


def _hg_id(p):
    m = _re_hg.search(r'/(\d+)(?:/|$)', p)
    return int(m.group(1)) if m else None


def _hg_antes_busca(p, rid):
    """O registro como estava ANTES de gravar (so onde da para buscar)."""
    if rid is None:
        return None
    if _hg_casa(p, '/api/confirmacoes'):
        return db.get_confirmacao(rid)
    lista = None
    if _hg_casa(p, '/api/users'):
        lista = db.list_users()
    elif _hg_casa(p, '/api/employees'):
        lista = db.get_employees()
    elif _hg_casa(p, '/api/unidades'):
        lista = db.get_unidades()
    elif _hg_casa(p, '/api/atendentes'):
        lista = db.get_atendentes()
    if lista is None:
        return None
    return next((x for x in lista if isinstance(x, dict) and x.get('id') == rid), None)


@app.before_request
def _hg_antes():
    try:
        p = request.path
        if (request.method not in ('POST', 'PUT', 'DELETE', 'PATCH')
                or not p.startswith('/api/') or not session.get('username')
                or any(_hg_casa(p, f) for f in HG_FORA)):
            return
        g._hg_antes = _hg_antes_busca(p, _hg_id(p))
    except Exception as e:
        print('[historico] antes:', e, flush=True)


def _hg_data_ref(p, corpo, antes=None):
    m = _re_hg.search(r'\d{4}-\d{2}-\d{2}', p)
    if m:
        return m.group(0)
    ds = ''
    if isinstance(antes, dict):            # a linha da confirmacao ja tem o dia dela
        ds = antes.get('data_str') or ''
    if not ds and isinstance(corpo, dict):
        ds = corpo.get('data_str') or corpo.get('data') or ''
        if not ds and isinstance(corpo.get('rows'), list) and corpo['rows']:
            r0 = corpo['rows'][0]
            ds = r0.get('data_str', '') if isinstance(r0, dict) else ''
    ds = str(ds or request.args.get('data_str') or '').strip()
    m = _re_hg.match(r'^(\d{2})/(\d{2})/(\d{4})$', ds)
    if m:
        return '%s-%s-%s' % (m.group(3), m.group(2), m.group(1))
    if _re_hg.match(r'^\d{4}-\d{2}-\d{2}$', ds):
        return ds
    try:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo('America/Sao_Paulo')).strftime('%Y-%m-%d')
    except Exception:
        return datetime.now().strftime('%Y-%m-%d')


def _hg_nome(antes, corpo, p, rid):
    for fonte in (antes, corpo):
        if isinstance(fonte, dict):
            for k in ('username', 'nome', 'name', 'cliente', 'tmk'):
                v = str(fonte.get(k) or '').strip()
                if v and not HG_SEGREDO.search(k):
                    return v
    if _hg_casa(p, '/api/siglas') and request.method == 'DELETE':
        return unquote(p.rsplit('/', 1)[-1])
    return ('#%d' % rid) if rid is not None else ''


def _hg_plano(v):
    """Lista de textos vira um texto so ('a, b, c'): fica legivel no
    historico e a troca de ordem nao conta como mudanca."""
    if isinstance(v, dict):
        return {k: _hg_plano(x) for k, x in v.items()}
    if isinstance(v, list) and all(not isinstance(x, (dict, list)) for x in v):
        return ', '.join(sorted(str(x) for x in v))
    return v


def _hg_rot(k):
    return HG_ROTULO.get(k) or HIST_CAMPOS.get(k) or str(k).replace('_', ' ').upper()


def _hg_mudancas(p, corpo, antes, linha):
    met = request.method
    fim = p.rstrip('/').rsplit('/', 1)[-1]
    if p.endswith('/password'):
        return [(linha, 'SENHA', '', '(trocada)')], 'ALTEROU'
    if _hg_casa(p, '/api/meu_rd_token'):
        return [('', 'TOKEN DO RD', '', '(apagado)' if met == 'DELETE' else '(trocado)')], 'ALTEROU'
    if _hg_casa(p, '/api/indicacoes') or _hg_casa(p, '/api/crm_trocas'):
        res = {'aprovar': 'APROVADO', 'recusar': 'RECUSADO'}.get(fim, fim.upper())
        return [(linha, 'PEDIDO', '', res)], 'ALTEROU'
    if p.endswith('/clear_day'):
        return [('', '(dia limpo)', '', '')], 'LIMPOU'
    if met == 'DELETE':
        return [(linha, '(linha removida)', '', '')], 'APAGOU'
    if not isinstance(corpo, dict):
        return [(linha, 'GRAVOU', '', '')], 'ALTEROU'
    if fim == 'bulk' and isinstance(corpo.get('rows'), list):
        return [('', 'IMPORTOU', '', '%d linha(s)' % len(corpo['rows']))], 'CRIOU'
    if fim == 'ordem':
        n = len(corpo.get('ids') or [])
        return [('', 'ORDEM DAS LINHAS', '', '%d linha(s)' % n)], 'ALTEROU'
    if fim == 'cores':
        n = sum(len(x.get('ids') or []) for x in (corpo.get('grupos') or [])
                if isinstance(x, dict))
        return [('', 'COR', '', '%d caixa(s)' % n)], 'ALTEROU'
    if set(corpo.keys()) >= {'de', 'para'} and len(corpo) <= 3:
        return [(linha, 'NOME', _hist_val(corpo.get('de')), _hist_val(corpo.get('para')))], 'ALTEROU'
    cria = met == 'POST' and _hg_id(p) is None and not antes
    mud = []
    for k, v in corpo.items():
        if HG_SEGREDO.search(str(k)):
            mud.append((linha, _hg_rot(k), '', '(oculto)'))
            continue
        if isinstance(v, list):
            mud.append((linha, _hg_rot(k), '', '%d item(ns)' % len(v)))
            continue
        de_v = antes.get(k) if isinstance(antes, dict) else None
        if isinstance(v, dict):
            pa, pd = {}, {}
            if isinstance(de_v, dict):
                _hist_achata(_hg_plano(de_v), (), pa)
            _hist_achata(_hg_plano(v), (), pd)
            for cam in list(pa.keys()) + [c for c in pd if c not in pa]:
                if pa.get(cam, '') != pd.get(cam, ''):
                    mud.append((linha, _hg_rot(k) + ' · ' + ' · '.join(cam).upper(),
                                pa.get(cam, ''), pd.get(cam, '')))
            continue
        de, para = _hist_val(de_v), _hist_val(v)
        if isinstance(antes, dict) and de == para:
            continue                       # nao mudou de verdade
        mud.append((linha, _hg_rot(k), de, para))
    return mud, ('CRIOU' if cria else 'ALTEROU')


@app.after_request
def _hg_depois(response):
    try:
        p = request.path
        if (request.method not in ('POST', 'PUT', 'DELETE', 'PATCH')
                or not p.startswith('/api/') or not (200 <= response.status_code < 300)
                or not session.get('username') or getattr(g, '_hist_lote', None)
                or any(_hg_casa(p, f) for f in HG_FORA)):
            return response
        corpo = request.get_json(silent=True)
        sigilo = _hg_casa(p, '/api/indicacoes') or _hg_casa(p, '/api/crm_trocas')
        if sigilo:
            corpo = None                   # pode ter dado de saude: so a acao
        antes = getattr(g, '_hg_antes', None)
        rid = _hg_id(p)
        linha = _hg_nome(None if sigilo else antes, corpo, p, rid)
        mud, acao = _hg_mudancas(p, corpo, antes, linha)
        if not mud:
            return response
        quem = _hist_quem()
        rota = request.method + ' ' + p
        lote = _hist_lote()
        aba = _hg_tela(p)
        data_ref = _hg_data_ref(p, corpo, None if sigilo else antes)
        itens = [{'usuario': quem[:120], 'aba': aba[:120], 'data_ref': data_ref[:20],
                  'linha': str(l)[:200], 'campo': str(c)[:200],
                  'de': str(de)[:300], 'para': str(pa)[:300], 'rota': rota[:200],
                  'lote': lote, 'acao': acao, 'resumo_de': '', 'resumo_para': ''}
                 for l, c, de, pa in mud[:HIST_MAX]]
        db.registra_historico(itens)
    except Exception as e:
        print('[historico] geral:', e, flush=True)
    return response
# ── Bootstrap ─────────────────────────────────────────────────────────────────
# Inicializa o banco assim que o módulo é importado (necessário pro Gunicorn
# em produção). Em dev, o `python app.py` também passa por aqui antes do run.
db.init_db()
if __name__ == '__main__':
    debug = os.getenv('FLASK_DEBUG', '0') == '1'
    port = int(os.getenv('PORT', '5000'))
    print(f"\nSistema de Agendamentos rodando em http://localhost:{port}")
    print(f"  debug={debug}\n")
    app.run(debug=debug, port=port)
