"""
Camada de banco de dados do sistema Connecting.
Usa SQLAlchemy como ORM/Core, o que permite o MESMO codigo rodar em:
  - SQLite (desenvolvimento local — sem configurar nada, gera agendamentos.db)
  - PostgreSQL (producao — basta definir DATABASE_URL no ambiente)
A escolha do banco e feita pela variavel de ambiente DATABASE_URL.
Exemplo de URL PostgreSQL: postgresql+psycopg2://user:pass@host:5432/dbname
A API publica (funcoes que app.py chama) NAO mudou: get_employees,
create_employee, verify_password, etc. continuam com a mesma assinatura.
"""
import os
import re
import json
from datetime import datetime
from sqlalchemy import Float
from sqlalchemy import (
    create_engine, Column, Integer, String, Text, UniqueConstraint, Index,
    select, insert, update, delete, func, and_, text,
)
from sqlalchemy.orm import declarative_base, sessionmaker
from werkzeug.security import generate_password_hash, check_password_hash
# ---- Conexao ----------------------------------------------------------------
DB_PATH = os.path.join(os.path.dirname(__file__), 'agendamentos.db')
DEFAULT_SQLITE_URL = f"sqlite:///{DB_PATH}"
# Em producao: definir DATABASE_URL apontando pro PostgreSQL.
# Em dev: sem variavel, usa SQLite local automaticamente.
DATABASE_URL = os.environ.get('DATABASE_URL', DEFAULT_SQLITE_URL)
# Railway/Heroku as vezes usam 'postgres://' (legado); SQLAlchemy 2.x exige 'postgresql://'
if DATABASE_URL.startswith('postgres://'):
    DATABASE_URL = DATABASE_URL.replace('postgres://', 'postgresql://', 1)
# Seleciona o driver correto por ambiente:
# - Vercel (serverless): pg8000 (Python puro, sem dependencias nativas)
# - Railway/local: psycopg2 (nativo, mais rapido)
is_serverless = os.environ.get('VERCEL') or os.environ.get('VERCEL_ENV')
if 'postgresql' in DATABASE_URL:
    # Remove driver existente para normalizar
    DATABASE_URL = re.sub(r'postgresql\+\w+://', 'postgresql://', DATABASE_URL)
    if is_serverless:
        DATABASE_URL = DATABASE_URL.replace('postgresql://', 'postgresql+pg8000://')
    else:
        DATABASE_URL = DATABASE_URL.replace('postgresql://', 'postgresql+psycopg2://')
_engine_kwargs = {}
if DATABASE_URL.startswith('sqlite'):
    _engine_kwargs['connect_args'] = {'check_same_thread': False}
engine = create_engine(DATABASE_URL, **_engine_kwargs, pool_pre_ping=True, future=True)
SessionLocal = sessionmaker(bind=engine, autoflush=False, future=True)
Base = declarative_base()
DEFAULT_ADMIN_USER = os.environ.get('ADMIN_USER', 'admin')
# Senha do admin inicial vem do ambiente (ADMIN_PASS).
# Em dev, se não definida, usa um padrão que DEVE ser trocado no 1º login.
# Em produção (DATABASE_URL definido) sem ADMIN_PASS, gera uma senha aleatória forte.
DEFAULT_ADMIN_PASS = os.environ.get('ADMIN_PASS')
# ---- Modelos ----------------------------------------------------------------
class Employee(Base):
    __tablename__ = 'employees'
    id     = Column(Integer, primary_key=True, autoincrement=True)
    name   = Column(String(200), nullable=False)
    unit   = Column(String(100), nullable=False)
    active = Column(Integer, default=1)
    funcao = Column(String(20), default='ATENDENTE')
    __table_args__ = (
        Index('idx_emp_unit_active', 'unit', 'active'),
    )
class Appointment(Base):
    __tablename__ = 'appointments'
    id     = Column(Integer, primary_key=True, autoincrement=True)
    unit   = Column(String(100), nullable=False)
    date   = Column(String(10),  nullable=False)
    leader = Column(String(200), default='')
    rows   = Column(Text, default='[]')
    comparecimento_data = Column(Text, default='{}')
    __table_args__ = (
        UniqueConstraint('unit', 'date', name='uq_unit_date'),
        Index('idx_appt_date', 'date'),
        Index('idx_appt_unit_date', 'unit', 'date'),
    )
class User(Base):
    __tablename__ = 'users'
    id            = Column(Integer, primary_key=True, autoincrement=True)
    username      = Column(String(150), nullable=False, unique=True)
    password_hash = Column(String(300), nullable=False)
    role          = Column(String(50), default='all')  # 'agendamento', 'confirmacao', 'all', 'admin'
    permissoes    = Column(Text, default='')   # JSON do acesso personalizado
    created_at    = Column(String(40),  default=lambda: datetime.utcnow().isoformat())
    __table_args__ = (
        Index('idx_users_username', 'username'),
    )
class Confirmacao(Base):
    __tablename__ = 'confirmacoes'
    id        = Column(Integer, primary_key=True, autoincrement=True)
    atendente = Column(String(200), default='')   # dona da confirmacao (VIVIANE, LUANE, etc.)
    mes       = Column(String(20),  default='')
    data_str  = Column(String(10),  default='')   # DD/MM/YYYY
    cliente   = Column(String(300), default='')
    tmk       = Column(String(200), default='')
    unidade   = Column(String(100), default='')
    horario   = Column(String(20),  default='')
    contato   = Column(String(100), default='')
    flag      = Column(String(100), default='')
    observacao = Column(Text, default='')
    created_at = Column(String(40), default=lambda: datetime.utcnow().isoformat())
    # posicao escolhida a mao na tela (arrastar a linha). Vazio = ordem por horario.
    ordem     = Column(Integer, nullable=True)
      # cor de fundo de cada caixa, igual ao balde do Excel: {"cliente":"#ffd966",...}
    cores     = Column(Text, default='')
    __table_args__ = (
        Index('idx_conf_mes', 'mes'),        Index('idx_conf_data', 'data_str'),
        Index('idx_conf_atendente', 'atendente'),
    )
class Meta(Base):
    __tablename__ = 'metas'
    id         = Column(Integer, primary_key=True, autoincrement=True)
    ano        = Column(Integer, nullable=False)
    mes        = Column(Integer, nullable=False)          # 1 a 12
    unidade    = Column(String(100), nullable=False)      # PARÁ, MANAUS, etc.
    bairro     = Column(String(120), default='')          # só para a PARÁ; vazio nas demais
    meta_agend = Column(Integer, default=0)
    meta_comp  = Column(Integer, default=0)
    meta_comp_dia = Column(Float, default=0)              # META COMP DIA
    meta_dia   = Column(Float, default=0)
    meta_hora  = Column(Float, default=0)
    meta_conv  = Column(Integer, default=0)               # porcentagem 0-100
    updated_at = Column(String(40), default='')
    __table_args__ = (
        UniqueConstraint('ano', 'mes', 'unidade', 'bairro', name='uq_meta_periodo'),
        Index('idx_meta_mes', 'ano', 'mes'),
    )
class Fonte(Base):
    __tablename__ = 'fontes'
    id     = Column(Integer, primary_key=True, autoincrement=True)
    chave  = Column(String(40), nullable=False, unique=True)   # prefixo dos dados: wbp -> wbp_lead / wbp_ags
    nome   = Column(String(80), nullable=False)                # rotulo exibido: WBP
    ordem  = Column(Integer, default=0)
    __table_args__ = (
        Index('idx_fonte_ordem', 'ordem'),
    )
class Unidade(Base):
    __tablename__ = 'unidades'
    id     = Column(Integer, primary_key=True, autoincrement=True)
    nome   = Column(String(100), nullable=False, unique=True)
    regiao = Column(String(100), default='')   # estado/localidade: Pará, Amazonas...
    ordem  = Column(Integer, default=0)
    # Unidade que agenda para um dia fixo da semana (o "AGENDAMENTO SÁBADO").
    # Guarda o dia como numero: '0' domingo ... '6' sabado. Em branco = unidade
    # comum. E numero, e nao o nome do dia, para nao depender de acento nem de
    # como alguem escreveu "sabado" — foi assim que a tela quebrou uma vez.
    agend_dia = Column(String(10), default='')
    # Modo TV do cartao "Agendamentos do dia": a unidade aparece na tela
    # cheia? soma no TOTAL DO DIA? 1 = sim, 0 = nao. Nascem ligadas, entao
    # enquanto ninguem desmarcar nada o painel continua exatamente como era.
    tv_mostrar = Column(Integer, default=1)
    tv_somar   = Column(Integer, default=1)
class Atendente(Base):
    __tablename__ = 'atendentes'
    id    = Column(Integer, primary_key=True, autoincrement=True)
    nome  = Column(String(100), nullable=False, unique=True)
    ordem = Column(Integer, default=0)
class Sigla(Base):
    __tablename__ = 'siglas'
    id    = Column(Integer, primary_key=True, autoincrement=True)
    nome  = Column(String(20), nullable=False, unique=True)
    ordem = Column(Integer, default=0)
class Bairro(Base):
    """Bairros/clinicas de cada unidade. Alimentam o Comparecimento,
    as Metas e o 'Ver bairros' do Resumo Geral."""
    __tablename__ = 'bairros'
    id      = Column(Integer, primary_key=True, autoincrement=True)
    unidade = Column(String(100), nullable=False)
    nome    = Column(String(120), nullable=False)
    ordem   = Column(Integer, default=0)
    __table_args__ = (
        UniqueConstraint('unidade', 'nome', name='uq_bairro_unidade'),
        Index('idx_bairro_unidade', 'unidade'),
    )
class LeadOpcao(Base):
    """Opcoes de LOCAL e AGENCIA da tela Leads Recebidos."""
    __tablename__ = 'lead_opcoes'
    id    = Column(Integer, primary_key=True, autoincrement=True)
    tipo  = Column(String(20), nullable=False)    # 'local' ou 'agencia'
    nome  = Column(String(120), nullable=False)
    ordem = Column(Integer, default=0)
    __table_args__ = (
        UniqueConstraint('tipo', 'nome', name='uq_lead_opcao'),
        Index('idx_lead_opcao_tipo', 'tipo'),
    )
from sqlalchemy import text as _sa_text
class CrmTroca(Base):
    """Pedido de troca de responsavel no RD Station, vindo da extensao.

    Guardamos o NOME do responsavel novo e o ID dele NO RD: o nome e para a
    lider ler na tela, o id e o que o RD aceita na hora de trocar de verdade.
    O Connecting nao traduz esse id — ele vai direto para o RD.
    """
    __tablename__ = 'crm_trocas'
    id            = Column(Integer, primary_key=True, autoincrement=True)
    criado_em     = Column(String(40), default=lambda: datetime.utcnow().isoformat())
    solicitante       = Column(String(200), default='')
    solicitante_email = Column(String(200), default='')
    unidade       = Column(String(100), default='')   # Unidade de Agendamento do deal
    deal_id       = Column(String(60),  default='')   # id da negociacao no RD
    deal_url      = Column(String(400), default='')
    lead_nome     = Column(String(300), default='')
    etapa         = Column(String(120), default='')
    funil         = Column(String(120), default='')
    resp_atual    = Column(String(200), default='')
    resp_novo     = Column(String(200), default='')
    resp_novo_id  = Column(String(60),  default='')   # user_id do RD
    status        = Column(String(20),  default='pendente')  # pendente|feito|recusado|erro
    resolvido_por = Column(String(200), default='')
    resolvido_em  = Column(String(40),  default='')
    erro          = Column(Text, default='')
    __table_args__ = (
        Index('idx_crm_troca_status', 'status'),
        Index('idx_crm_troca_criado', 'criado_em'),
        # O mesmo operador nao enfileira duas vezes a mesma negociacao enquanto
        # a primeira nao for resolvida. O indice e PARCIAL: so vale para
        # 'pendente', entao pedir de novo depois de resolvido continua liberado.
        # O nome entra na chave junto com o e-mail porque pedido sem e-mail
        # senao travaria todos os operadores na mesma negociacao.
        Index('uq_crm_troca_pendente',
              'deal_id', 'solicitante_email', 'solicitante',
              unique=True,
              postgresql_where=_sa_text("status = 'pendente'"),
              sqlite_where=_sa_text("status = 'pendente'")),
    )
class CrmToken(Base):
    """Token pessoal de cada lider no RD Station.

    Uma linha por usuario do Connecting. O token fica CIFRADO: um vazamento
    do banco sozinho nao entrega nada, porque a chave mora no ambiente do
    servidor. O valor nunca volta para a tela, nem para a dona dele.
    """
    __tablename__ = 'crm_tokens'
    id         = Column(Integer, primary_key=True, autoincrement=True)
    user_id    = Column(Integer, nullable=False, unique=True)
    token_cif  = Column(Text, default='')
    criado_em  = Column(String(40), default=lambda: datetime.utcnow().isoformat())
    ultimo_uso = Column(String(40), default='')
    # Quem e o dono do token no RD. Vem da propria conferencia do token e
    # fica em claro de proposito: a tela precisa dizer DE QUEM e o token sem
    # abrir o segredo a cada carregamento.
    rd_nome    = Column(String(200), default='')
    rd_email   = Column(String(200), default='')
    rd_org     = Column(String(200), default='')
    __table_args__ = (
        Index('idx_crm_token_user', 'user_id'),
    )
# ---- Inicializacao ----------------------------------------------------------
def init_db():
    """Cria tabelas e indices se ainda nao existirem. Idempotente.
    Em ambiente serverless (Vercel), o DDL e pulado para evitar timeout —
    as tabelas devem ser criadas via script separado (veja create_tables.py)."""
    is_serverless = os.environ.get('VERCEL') or os.environ.get('VERCEL_ENV')
    if is_serverless:
        # No Vercel: assume que o banco ja existe.
        # Apenas garante o admin sem rodar CREATE TABLE / ALTER TABLE.
        try:
            ensure_default_admin()
        except Exception as e:
            print("ERRO AO CRIAR ADMIN:", e)
        return
    try:
        Base.metadata.create_all(engine)
    except Exception as e:
        # Os 2 workers podem tentar criar a mesma tabela ao mesmo tempo no 1o boot.
        print("[init] create_all ignorado (tabela ja criada por outro worker):", e)
    _run_migrations()
    ensure_default_admin()
    ensure_default_fontes()
    ensure_default_unidades()
    ensure_default_atendentes()
    ensure_default_siglas()
    ensure_default_bairros()
    ensure_default_lead_opcoes()
    ensure_default_locais_hh()
    ensure_default_flags()
def _run_migrations():
    """Aplica migrações incrementais no banco existente (idempotente).

    Antes de criar uma coluna, pergunta ao banco se ela ja existe. Antes o
    ALTER TABLE rodava sempre e o banco respondia "already exists": nao
    quebrava nada, mas enchia o log de erro a cada Implantar — e em dobro,
    porque sobem dois processos.
    """
    from sqlalchemy import inspect as _sa_inspect
    COLUNAS = (
        ('metas',        'meta_dia',      'DOUBLE PRECISION DEFAULT 0'),
        ('metas',        'meta_hora',     'DOUBLE PRECISION DEFAULT 0'),
        ('metas',        'meta_comp_dia', 'DOUBLE PRECISION DEFAULT 0'),
        ('users',        'role',          "VARCHAR(50) DEFAULT 'all'"),
        ('users',        'permissoes',    "TEXT DEFAULT ''"),
        ('confirmacoes', 'atendente',     "VARCHAR(200) DEFAULT ''"),
        ('confirmacoes', 'ordem',         'INTEGER'),
        ('confirmacoes', 'cores',         "TEXT DEFAULT ''"),
        ('employees',    'funcao',        "VARCHAR DEFAULT 'ATENDENTE'"),
        ('unidades',     'regiao',        "VARCHAR(100) DEFAULT ''"),
        ('unidades',     'agend_dia',     "VARCHAR(10) DEFAULT ''"),
        ('unidades',     'tv_mostrar',    'INTEGER DEFAULT 1'),
        ('unidades',     'tv_somar',      'INTEGER DEFAULT 1'),
        ('ocorrencias',  'data_fim',      "VARCHAR(10) DEFAULT ''"),
        ('crm_tokens',   'rd_nome',       "VARCHAR(200) DEFAULT ''"),
        ('crm_tokens',   'rd_email',      "VARCHAR(200) DEFAULT ''"),
        ('crm_tokens',   'rd_org',        "VARCHAR(200) DEFAULT ''"),
    )
    try:
        insp = _sa_inspect(engine)
        tabelas = set(insp.get_table_names())
        existentes = {t: {c['name'] for c in insp.get_columns(t)}
                      for t in {x[0] for x in COLUNAS} if t in tabelas}
    except Exception as e:
        print("[migration] nao consegui ler as colunas:", e, flush=True)
        return
    with engine.connect() as conn:
        for tabela, coluna, tipo in COLUNAS:
            if tabela not in existentes or coluna in existentes[tabela]:
                continue          # ja existe: nao pede de novo
            try:
                conn.execute(text("ALTER TABLE %s ADD COLUMN %s %s" % (tabela, coluna, tipo)))
                conn.commit()
                print("[migration] Coluna '%s' adicionada à tabela %s." % (coluna, tabela))
            except Exception:
                conn.rollback()   # o outro processo criou no mesmo instante
        # Registro antigo vira periodo de um dia so (fim = inicio)
        try:
            conn.execute(text("UPDATE ocorrencias SET data_fim = data "
                              "WHERE data_fim IS NULL OR data_fim = ''"))
            conn.commit()
        except Exception:
            conn.rollback()
def ensure_default_admin():
    """Se nao houver nenhum usuario, cria o admin inicial (papel 'admin')."""
    import secrets
    with SessionLocal() as s:
        n = s.scalar(select(func.count(User.id)))
        if n == 0:
            senha = DEFAULT_ADMIN_PASS
            gerada = False
            if not senha:
                if not DATABASE_URL.startswith('sqlite'):
                    senha = secrets.token_urlsafe(12)
                    gerada = True
                else:
                    senha = 'trocar-senha-123'
            s.add(User(
                username=DEFAULT_ADMIN_USER,
                password_hash=generate_password_hash(senha),
                role='admin',
            ))
            s.commit()
            print("\n[!] Nenhum usuario encontrado. Criado admin inicial:")
            print(f"    usuario: {DEFAULT_ADMIN_USER}")
            if gerada:
                print(f"    senha (ALEATORIA, anote agora): {senha}")
            else:
                print(f"    senha: {senha}")
            print(f"    >>> TROQUE essa senha apos o primeiro login! <<<\n")
# ---- Equipe de confirmacao (atendentes) -------------------------------------
ATENDENTES_PADRAO = ['VIVIANE', 'DIELLEM', 'LIVYA', 'KEILANE', 'LUANE', 'MARIA']
def ensure_default_atendentes():
    """Semeia a equipe que ja existia, se a tabela estiver vazia."""
    try:
        with SessionLocal() as s:
            if s.scalar(select(func.count(Atendente.id))) == 0:
                for i, nome in enumerate(ATENDENTES_PADRAO, start=1):
                    s.add(Atendente(nome=nome, ordem=i))
                s.commit()
                print("[init] Equipe de confirmacao padrao criada.")
    except Exception as e:
        print("ERRO AO CRIAR EQUIPE PADRAO:", e)
def get_atendentes():
    with SessionLocal() as s:
        rows = s.scalars(select(Atendente).order_by(Atendente.ordem, Atendente.id)).all()
        return [{'id': r.id, 'nome': r.nome, 'ordem': r.ordem or 0} for r in rows]
def create_atendente(nome):
    nome = (nome or '').strip().upper()
    if not nome:
        raise ValueError("Informe o nome da pessoa.")
    if len(nome) > 100:
        raise ValueError("Nome muito longo.")
    with SessionLocal() as s:
        if s.scalar(select(Atendente).where(Atendente.nome == nome)):
            raise ValueError(f"'{nome}' ja esta na equipe.")
        prox = (s.scalar(select(func.max(Atendente.ordem))) or 0) + 1
        a = Atendente(nome=nome, ordem=prox)
        s.add(a)
        s.commit()
        s.refresh(a)
        return {'id': a.id, 'nome': a.nome, 'ordem': a.ordem}
def renomear_atendente(aid, novo_nome):
    """Renomeia a pessoa da equipe e arrasta o historico dela.

    O nome e a chave: 'confirmacoes' guarda o nome em TEXTO. Trocar so em
    'atendentes' faria as confirmacoes dela sumirem da aba, sem erro nenhum.
    As duas tabelas mudam na MESMA transacao.
    """
    novo = (novo_nome or '').strip().upper()
    if not novo:
        raise ValueError("Informe o novo nome.")
    if len(novo) > 100:
        raise ValueError("Nome muito longo.")
    with SessionLocal() as s:
        a = s.scalar(select(Atendente).where(Atendente.id == aid))
        if not a:
            raise ValueError("Pessoa nao encontrada.")
        antigo = a.nome
        if antigo == novo:
            return {'id': aid, 'nome': novo, 'antigo': antigo, 'confirmacoes': 0}
        if s.scalar(select(Atendente).where(Atendente.nome == novo)):
            raise ValueError(f"'{novo}' ja esta na equipe.")
        n = s.scalar(select(func.count(Confirmacao.id)).where(
            Confirmacao.atendente == antigo)) or 0
        s.execute(update(Confirmacao).where(Confirmacao.atendente == antigo)
                  .values(atendente=novo))
        # quem so tinha acesso a aba dela continua tendo, com o nome novo
        for u in s.scalars(select(User).where(User.role == 'personalizado')).all():
            p = _safe_json_loads(u.permissoes, {})
            lst = p.get('atendentes')
            if isinstance(lst, list) and any(str(x).strip().upper() == antigo for x in lst):
                p['atendentes'] = [novo if str(x).strip().upper() == antigo else x
                                   for x in lst]
                u.permissoes = json.dumps(p, ensure_ascii=False)
        a.nome = novo
        s.commit()
    return {'id': aid, 'nome': novo, 'antigo': antigo, 'confirmacoes': n}
def count_confirmacoes_atendente(nome):
    with SessionLocal() as s:
        return s.scalar(select(func.count(Confirmacao.id)).where(
            Confirmacao.atendente == nome
        )) or 0
def delete_atendente(aid):
    with SessionLocal() as s:
        s.execute(delete(Atendente).where(Atendente.id == aid))
        s.commit()
# ---- Siglas do fechamento ---------------------------------------------------
SIGLAS_PADRAO = ['JB', 'TL', 'CN', 'AM', 'ANA', 'MAR', 'CAST', 'JUR',
                 'MB', 'CAP', 'MAN 1', 'MAN 2', 'MAN 3', 'MA', 'FORT']
def ensure_default_siglas():
    """Semeia as siglas que ja existiam fixas no Fechamento, se a tabela
    estiver vazia. Quem apagar todas nao as ve voltar: so semeia no comeco."""
    try:
        with SessionLocal() as s:
            if s.scalar(select(func.count(Sigla.id))) == 0:
                for i, nome in enumerate(SIGLAS_PADRAO, start=1):
                    s.add(Sigla(nome=nome, ordem=i))
                s.commit()
                print("[init] Siglas padrao do Fechamento criadas.")
    except Exception as e:
        print("ERRO AO CRIAR SIGLAS PADRAO:", e)
def get_siglas():
    with SessionLocal() as s:
        rows = s.scalars(select(Sigla).order_by(Sigla.ordem, Sigla.id)).all()
        return [{'id': r.id, 'nome': r.nome, 'ordem': r.ordem or 0} for r in rows]
def create_sigla(nome):
    nome = (nome or '').strip().upper()
    if not nome:
        raise ValueError("Informe a sigla.")
    if len(nome) > 20:
        raise ValueError("Sigla muito longa (maximo 20).")
    with SessionLocal() as s:
        if s.scalar(select(Sigla).where(Sigla.nome == nome)):
            raise ValueError(f"A sigla '{nome}' ja existe.")
        prox = (s.scalar(select(func.max(Sigla.ordem))) or 0) + 1
        g = Sigla(nome=nome, ordem=prox)
        s.add(g)
        s.commit()
        s.refresh(g)
        return {'id': g.id, 'nome': g.nome, 'ordem': g.ordem}
def delete_sigla(nome):
    """Remove pelo nome — e o que a tela tem em maos. Os numeros ja lancados
    continuam no registro de cada dia; so deixam de ser mostrados."""
    nome = (nome or '').strip().upper()
    with SessionLocal() as s:
        s.execute(delete(Sigla).where(Sigla.nome == nome))
        s.commit()
# ---- Unidades ---------------------------------------------------------------
UNIDADES_PADRAO = ["PARÁ", "MANAUS", "MANOA", "SÃO LUIZ", "FORTALEZA", "AÇÃO"]
# Regiao (estado) de cada unidade que ja existia
REGIOES_PADRAO = {
    'PARÁ': 'Pará', 'MANAUS': 'Amazonas', 'MANOA': 'Amazonas',
    'MANAUS CENTRO': 'Amazonas', 'SÃO LUIZ': 'Maranhão',
    'FORTALEZA': 'Ceará', 'AÇÃO': 'Ação',
}
def ensure_default_unidades():
    """Semeia as unidades que ja existiam, se a tabela estiver vazia.
    E preenche a regiao das que ja estao cadastradas sem regiao."""
    try:
        with SessionLocal() as s:
            if s.scalar(select(func.count(Unidade.id))) == 0:
                for i, nome in enumerate(UNIDADES_PADRAO, start=1):
                    s.add(Unidade(nome=nome, regiao=REGIOES_PADRAO.get(nome, ''), ordem=i))
                s.commit()
                print("[init] Unidades padrao criadas.")
            else:
                # Primeira vez que a coluna existe: completa o que esta em branco
                mudou = False
                for u in s.scalars(select(Unidade)).all():
                    if not (u.regiao or '').strip() and u.nome in REGIOES_PADRAO:
                        u.regiao = REGIOES_PADRAO[u.nome]
                        mudou = True
                if mudou:
                    s.commit()
                    print("[init] Regioes das unidades existentes preenchidas.")
    except Exception as e:
        print("ERRO AO CRIAR UNIDADES PADRAO:", e)
DIAS_SEMANA = ('0', '1', '2', '3', '4', '5', '6')   # 0=domingo ... 6=sabado


def _dia_valido(v):
    """Aceita so '' ou um dia de 0 a 6. Recusar aqui evita o lixo chegar no
    banco e so aparecer meses depois, numa tela que nao liga mais."""
    v = str(v or '').strip()
    if v and v not in DIAS_SEMANA:
        raise ValueError("Dia da semana invalido.")
    return v


def _tv_flag(v, padrao=1):
    """Le a marca do modo TV. None (coluna recem-criada) vale como ligada."""
    if v is None:
        return bool(padrao)
    if isinstance(v, str):
        return v.strip() not in ('', '0', 'false', 'False')
    return bool(v)


def get_unidades():
    with SessionLocal() as s:
        rows = s.scalars(select(Unidade).order_by(Unidade.ordem, Unidade.id)).all()
        return [{'id': r.id, 'nome': r.nome, 'regiao': r.regiao or '',
                 'ordem': r.ordem or 0, 'agend_dia': r.agend_dia or '',
                 'tv_mostrar': _tv_flag(r.tv_mostrar),
                 'tv_somar':   _tv_flag(r.tv_somar)}
                for r in rows]


def set_agend_dia_unidade(uid, agend_dia):
    """Marca (ou desmarca) a unidade como "agenda para um dia fixo".

    So um rotulo na unidade — nao mexe em nenhum lancamento. O que ja foi
    gravado continua onde esta; muda o que o painel faz com ele daqui para
    frente.
    """
    dia = _dia_valido(agend_dia)
    with SessionLocal() as s:
        s.execute(update(Unidade).where(Unidade.id == uid).values(agend_dia=dia))
        s.commit()
    return {'id': uid, 'agend_dia': dia}


def set_tv_unidade(uid, tv_mostrar=None, tv_somar=None):
    """Liga/desliga a unidade no modo TV. So rotulo — nao toca em lancamento.

    Cada marca e opcional: mandar so uma nao mexe na outra.
    """
    campos = {}
    if tv_mostrar is not None:
        campos['tv_mostrar'] = 1 if _tv_flag(tv_mostrar) else 0
    if tv_somar is not None:
        campos['tv_somar'] = 1 if _tv_flag(tv_somar) else 0
    if not campos:
        raise ValueError("Informe tv_mostrar ou tv_somar.")
    with SessionLocal() as s:
        s.execute(update(Unidade).where(Unidade.id == uid).values(**campos))
        s.commit()
        u = s.scalar(select(Unidade).where(Unidade.id == uid))
        if not u:
            raise ValueError("Unidade nao encontrada.")
        return {'id': u.id, 'nome': u.nome,
                'tv_mostrar': _tv_flag(u.tv_mostrar),
                'tv_somar':   _tv_flag(u.tv_somar)}
def get_regioes():
    """Lista das regioes em uso, sem repetir."""
    vistas, out = set(), []
    for u in get_unidades():
        r = (u.get('regiao') or '').strip()
        if r and r.lower() not in vistas:
            vistas.add(r.lower())
            out.append(r)
    return sorted(out, key=lambda x: x.lower())
def create_unidade(nome, regiao='', agend_dia='', tv_mostrar=True, tv_somar=True):
    nome = (nome or '').strip().upper()
    regiao = (regiao or '').strip()
    agend_dia = _dia_valido(agend_dia)
    if not nome:
        raise ValueError("Informe o nome da unidade.")
    if len(nome) > 100:
        raise ValueError("Nome da unidade muito longo.")
    if len(regiao) > 100:
        raise ValueError("Nome da regiao muito longo.")
    with SessionLocal() as s:
        if s.scalar(select(Unidade).where(Unidade.nome == nome)):
            raise ValueError(f"A unidade '{nome}' ja existe.")
        prox = (s.scalar(select(func.max(Unidade.ordem))) or 0) + 1
        u = Unidade(nome=nome, regiao=regiao, ordem=prox, agend_dia=agend_dia,
                    tv_mostrar=1 if _tv_flag(tv_mostrar) else 0,
                    tv_somar=1 if _tv_flag(tv_somar) else 0)
        s.add(u)
        s.commit()
        s.refresh(u)
        return {'id': u.id, 'nome': u.nome, 'regiao': u.regiao or '',
                'ordem': u.ordem, 'agend_dia': u.agend_dia or '',
                'tv_mostrar': _tv_flag(u.tv_mostrar),
                'tv_somar':   _tv_flag(u.tv_somar)}
def set_regiao_unidade(uid, regiao):
    """Renomeia/define a regiao de uma unidade. E so um rotulo — nao mexe em dados."""
    regiao = (regiao or '').strip()
    if len(regiao) > 100:
        raise ValueError("Nome da regiao muito longo.")
    with SessionLocal() as s:
        s.execute(update(Unidade).where(Unidade.id == uid).values(regiao=regiao))
        s.commit()
    return {'id': uid, 'regiao': regiao}
def renomear_unidade(uid, novo_nome):
    """Renomeia a unidade e arrasta junto TODO o historico.
    O nome e a chave do sistema: se so trocar em 'unidades', os dados viram orfaos."""
    novo = (novo_nome or '').strip().upper()
    if not novo:
        raise ValueError("Informe o novo nome da unidade.")
    if len(novo) > 100:
        raise ValueError("Nome da unidade muito longo.")
    with SessionLocal() as s:
        u = s.scalar(select(Unidade).where(Unidade.id == uid))
        if not u:
            raise ValueError("Unidade nao encontrada.")
        antigo = u.nome
        if antigo == novo:
            return {'id': uid, 'nome': novo}
        if s.scalar(select(Unidade).where(Unidade.nome == novo)):
            raise ValueError(f"Ja existe uma unidade chamada '{novo}'.")
        # 1) colunas que guardam o nome direto
        s.execute(update(Employee).where(Employee.unit == antigo).values(unit=novo))
        s.execute(update(Meta).where(Meta.unidade == antigo).values(unidade=novo))
        s.execute(update(Bairro).where(Bairro.unidade == antigo).values(unidade=novo))
        s.execute(update(Confirmacao).where(Confirmacao.unidade == antigo).values(unidade=novo))
        # 2) Hora a Hora, Comparecimento, Leads e Acompanhamento
        if _eh_postgres():
            # O banco troca o nome nas tabelas organizadas e na copia em JSON,
            # na mesma transacao do resto: ou muda tudo, ou nada.
            s.execute(text("SELECT renomear_unidade_registros(:a, :n)"),
                      {'a': antigo, 'n': novo})
        else:
            s.execute(update(Appointment).where(Appointment.unit == antigo).values(unit=novo))
            s.execute(update(Appointment).where(Appointment.unit == 'LEADS::' + antigo)
                      .values(unit='LEADS::' + novo))
            acomp = s.scalars(select(Appointment).where(Appointment.unit == 'ACOMP::GERAL')).all()
            for a in acomp:
                linhas = _safe_json_loads(a.rows, [])
                mudou = False
                for r in linhas:
                    if isinstance(r, dict) and r.get('unidade') == antigo:
                        r['unidade'] = novo
                        mudou = True
                if mudou:
                    a.rows = json.dumps(linhas, ensure_ascii=False)
        u.nome = novo
        s.commit()
    return {'id': uid, 'nome': novo}
def reordenar_unidades(ids):
    """Regrava o campo ordem conforme a sequencia de ids recebida.
    So muda a posicao de exibicao — nenhum dado de agendamento e tocado."""
    with SessionLocal() as s:
        for i, uid in enumerate(ids, start=1):
            try:
                s.execute(update(Unidade).where(Unidade.id == int(uid)).values(ordem=i))
            except (TypeError, ValueError):
                continue
        s.commit()
    return get_unidades()
def _appt_tem_dados(a):
    """True se o registro tem algo de verdade (nome, horario, lead ou comparecimento).
    Aceita o registro ja aberto (dict) ou a linha crua do banco."""
    if isinstance(a, dict):
        linhas = a.get('rows') or []
        comp = a.get('comparecimento_data') or {}
    else:
        linhas = _safe_json_loads(a.rows, [])
        comp = _safe_json_loads(a.comparecimento_data, {})
    for r in linhas:
        if not isinstance(r, dict):
            continue
        if (r.get('name') or '').strip():
            return True
        for v in (r.get('slots') or {}).values():
            if str(v).strip() not in ('', '0'):
                return True
        for v in (r.get('lead') or {}).values():
            if str(v).strip() not in ('', '0'):
                return True
    for v in (comp.values() if isinstance(comp, dict) else []):
        if isinstance(v, dict):
            for vv in v.values():
                if isinstance(vv, dict):
                    for x in vv.values():
                        if str(x).strip() not in ('', '0'):
                            return True
                elif str(vv).strip() not in ('', '0'):
                    return True
        elif str(v).strip() not in ('', '0'):
            return True
    return False
def count_appointments_unidade(nome):
    """Quantos dias com dados REAIS existem para a unidade (ignora registros vazios)."""
    regs = _appts_lista(unit=nome) + _appts_lista(unit='LEADS::' + nome)
    return sum(1 for a in regs if _appt_tem_dados(a))
def delete_unidade(uid):
    with SessionLocal() as s:
        u = s.scalar(select(Unidade).where(Unidade.id == uid))
        if u:
            # limpa os registros vazios que sobraram (dias abertos sem nada lancado)
            if _eh_postgres():
                # pelas funcoes do banco: limpam as tabelas organizadas e a
                # copia em JSON de cada dia, na mesma transacao
                for a in (_appts_lista(unit=u.nome) + _appts_lista(unit='LEADS::' + u.nome)):
                    s.execute(text("SELECT apagar_dia(:u, :d)"),
                              {'u': a['unit'], 'd': a['date']})
            else:
                s.execute(delete(Appointment).where(
                    Appointment.unit.in_([u.nome, 'LEADS::' + u.nome])
                ))
            # e os bairros cadastrados nessa unidade
            s.execute(delete(Bairro).where(Bairro.unidade == u.nome))
        s.execute(delete(Unidade).where(Unidade.id == uid))
        s.commit()
# ---- Bairros ----------------------------------------------------------------
# Os 10 do PARA ja existiam chumbados no codigo; viram cadastro.
BAIRROS_PADRAO = {
    'PARÁ': ['Ananindeua', 'Augusto', 'Capanema', 'Castanhal', 'Cidade Nova',
             'José Bonifácio', 'Jurunas', 'Marabá', 'Marambaia', 'Telegrafo'],
}
def ensure_default_bairros():
    """Semeia os bairros que ja existiam no codigo, se a tabela estiver vazia."""
    try:
        with SessionLocal() as s:
            if s.scalar(select(func.count(Bairro.id))) == 0:
                for unidade, nomes in BAIRROS_PADRAO.items():
                    for i, nome in enumerate(nomes, start=1):
                        s.add(Bairro(unidade=unidade, nome=nome, ordem=i))
                s.commit()
                print("[init] Bairros padrao criados.")
    except Exception as e:
        print("ERRO AO CRIAR BAIRROS PADRAO:", e)
def get_bairros(unidade=None):
    """Lista os bairros. Sem argumento, devolve de todas as unidades."""
    with SessionLocal() as s:
        q = select(Bairro)
        if unidade:
            q = q.where(Bairro.unidade == unidade)
        q = q.order_by(Bairro.unidade, Bairro.ordem, Bairro.id)
        rows = s.scalars(q).all()
        return [{'id': r.id, 'unidade': r.unidade, 'nome': r.nome,
                 'ordem': r.ordem or 0} for r in rows]
def get_bairros_por_unidade():
    """Devolve {'PARÁ': ['Augusto', ...], 'MANAUS': [...]} — pronto pro front."""
    mapa = {}
    for b in get_bairros():
        mapa.setdefault(b['unidade'], []).append(b['nome'])
    return mapa
def create_bairro(unidade, nome):
    unidade = (unidade or '').strip().upper()
    nome    = (nome or '').strip()
    if not unidade:
        raise ValueError("Informe a unidade do bairro.")
    if not nome:
        raise ValueError("Informe o nome do bairro.")
    if len(nome) > 120:
        raise ValueError("Nome do bairro muito longo.")
    with SessionLocal() as s:
        existe = s.scalar(select(Bairro).where(and_(
            Bairro.unidade == unidade, func.lower(Bairro.nome) == nome.lower()
        )))
        if existe:
            raise ValueError(f"O bairro '{nome}' ja existe em {unidade}.")
        prox = (s.scalar(select(func.max(Bairro.ordem)).where(
            Bairro.unidade == unidade)) or 0) + 1
        b = Bairro(unidade=unidade, nome=nome, ordem=prox)
        s.add(b)
        s.commit()
        s.refresh(b)
        return {'id': b.id, 'unidade': b.unidade, 'nome': b.nome, 'ordem': b.ordem}
def delete_bairro(bid):
    """Remove o bairro da lista. Os numeros ja lancados continuam no banco."""
    with SessionLocal() as s:
        s.execute(delete(Bairro).where(Bairro.id == bid))
        s.commit()
# ---- Fontes de leads --------------------------------------------------------
FONTES_PADRAO = [
    ('wbp',     'WBP',      1),
    ('vbot',    'VBOT',     2),
    ('antigos', 'ANTIGOS',  3),
    ('mkt',     'GERAÇÃO',  4),
    ('whats',   'TTK',      5),
    ('mabe',    'MABE',     6),
]
def ensure_default_fontes():
    """Semeia as fontes que ja existiam no sistema, se a tabela estiver vazia."""
    try:
        with SessionLocal() as s:
            if s.scalar(select(func.count(Fonte.id))) == 0:
                for chave, nome, ordem in FONTES_PADRAO:
                    s.add(Fonte(chave=chave, nome=nome, ordem=ordem))
                s.commit()
                print("[init] Fontes padrao criadas.")
    except Exception as e:
        print("ERRO AO CRIAR FONTES PADRAO:", e)
def _slug_fonte(txt):
    """Gera a chave a partir do nome: 'Meta Ads' -> 'meta_ads'."""
    import unicodedata
    t = unicodedata.normalize('NFKD', str(txt or '')).encode('ascii', 'ignore').decode()
    t = re.sub(r'[^A-Za-z0-9]+', '_', t).strip('_').lower()
    return t[:30]
def get_fontes():
    with SessionLocal() as s:
        rows = s.scalars(select(Fonte).order_by(Fonte.ordem, Fonte.id)).all()
        return [{'id': r.id, 'chave': r.chave, 'nome': r.nome, 'ordem': r.ordem or 0} for r in rows]
def create_fonte(nome, chave=None):
    nome = (nome or '').strip()
    if not nome:
        raise ValueError("Informe o nome da fonte.")
    ch = _slug_fonte(chave or nome)
    if not ch:
        raise ValueError("Nome invalido para gerar a chave da fonte.")
    with SessionLocal() as s:
        if s.scalar(select(Fonte).where(Fonte.chave == ch)):
            raise ValueError(f"Ja existe uma fonte com a chave '{ch}'.")
        prox = (s.scalar(select(func.max(Fonte.ordem))) or 0) + 1
        f = Fonte(chave=ch, nome=nome.upper(), ordem=prox)
        s.add(f)
        s.commit()
        s.refresh(f)
        return {'id': f.id, 'chave': f.chave, 'nome': f.nome, 'ordem': f.ordem}
def delete_fonte(fid):
    """Remove a fonte da lista. Os numeros ja lancados continuam no banco."""
    with SessionLocal() as s:
        s.execute(delete(Fonte).where(Fonte.id == fid))
        s.commit()
# ---- Helpers ----------------------------------------------------------------
def _safe_json_loads(s, default):
    try:
        return json.loads(s) if s else default
    except (ValueError, TypeError):
        return default
def _appt_to_dict(a):
    return {
        'id': a.id,
        'unit': a.unit,
        'date': a.date,
        'leader': a.leader or '',
        'rows': _safe_json_loads(a.rows, []),
        'comparecimento_data': _safe_json_loads(a.comparecimento_data, {}),
    }
# ---- Users / Auth -----------------------------------------------------------
def get_user_by_username(username):
    with SessionLocal() as s:
        u = s.scalar(select(User).where(User.username == username))
        if not u:
            return None
        return {'id': u.id, 'username': u.username,
                'password_hash': u.password_hash, 'created_at': u.created_at,
                'role': u.role or 'all'}
def verify_password(username, password):
    user = get_user_by_username(username)
    if not user:
        return None
    if check_password_hash(user['password_hash'], password):
        return {'id': user['id'], 'username': user['username'], 'role': user.get('role', 'all')}
    return None
def list_users():
    with SessionLocal() as s:
        users = s.scalars(select(User).order_by(User.username)).all()
    return [{'id': u.id, 'username': u.username, 'created_at': u.created_at,
             'role': u.role or 'all',
             'permissoes': _perm_limpa(_safe_json_loads(u.permissoes, {}))} for u in users]
def create_user(username, password, role='agendamento', permissoes=None):
    username = (username or '').strip()
    if not username:
        raise ValueError("Nome de usuario nao pode ser vazio.")
    if not password or len(password) < 8:
        raise ValueError("A senha precisa ter pelo menos 8 caracteres.")
    if get_user_by_username(username):
        raise ValueError("Esse nome de usuario ja existe.")
    with SessionLocal() as s:
        if role not in ('agendamento', 'confirmacao', 'ambos', 'all', 'admin',
                        'personalizado', 'visual'):
            role = 'agendamento'
        perm = json.dumps(_perm_limpa(permissoes), ensure_ascii=False) if role == 'personalizado' else ''
        u = User(username=username, password_hash=generate_password_hash(password),
                 role=role, permissoes=perm)
        s.add(u)
        s.commit()
        s.refresh(u)
        return u.id
def change_password(user_id, new_password):
    if not new_password or len(new_password) < 8:
        raise ValueError("A senha precisa ter pelo menos 8 caracteres.")
    with SessionLocal() as s:
        s.execute(
            update(User).where(User.id == user_id)
            .values(password_hash=generate_password_hash(new_password))
        )
        s.commit()
def delete_user(user_id):
    with SessionLocal() as s:
        s.execute(delete(User).where(User.id == user_id))
        s.commit()
def count_users():
    with SessionLocal() as s:
        return s.scalar(select(func.count(User.id)))
# ---- Acesso personalizado ---------------------------------------------------
# Guardado como JSON em users.permissoes. So vale quando role == 'personalizado'.
# Lista vazia = nada liberado. Quem nao e 'personalizado' nao usa isto para nada.
PERM_TELAS = ('resumo', 'acompanhamento', 'faltas', 'punicoes', 'leads', 'leadshh',
              'fechamento', 'crm', 'funcionarios', 'ajustes')


def _perm_limpa(dados):
    """Deixa so o que a gente reconhece. O que vem da tela nunca entra cru no
    banco: nome de tela desconhecido e descartado, repetido vira um so."""
    d = dados if isinstance(dados, dict) else {}

    def _lista(v):
        out, vistos = [], set()
        if isinstance(v, (list, tuple)):
            for x in v:
                t = str(x or '').strip()
                if t and t.upper() not in vistos:
                    vistos.add(t.upper())
                    out.append(t)
        return out

    return {
        'unidades':    _lista(d.get('unidades')),
        'telas':       [t for t in _lista(d.get('telas')) if t in PERM_TELAS],
        'atendentes':  _lista(d.get('atendentes')),
        'conf_geral':  bool(d.get('conf_geral')),
        'conf_equipe': bool(d.get('conf_equipe')),
    }


def get_user_permissoes(user_id):
    with SessionLocal() as s:
        u = s.scalar(select(User).where(User.id == user_id))
        if not u:
            return None
        return _perm_limpa(_safe_json_loads(u.permissoes, {}))


def set_user_permissoes(user_id, dados):
    """Regrava o acesso da pessoa. Devolve o que ficou gravado de verdade."""
    limpo = _perm_limpa(dados)
    with SessionLocal() as s:
        u = s.scalar(select(User).where(User.id == user_id))
        if not u:
            raise ValueError("Usuario nao encontrado.")
        u.permissoes = json.dumps(limpo, ensure_ascii=False)
        s.commit()
    return limpo
# ---- Employees --------------------------------------------------------------
def get_employees(unit=None, active=None):
    with SessionLocal() as s:
        q = select(Employee)
        if unit:
            q = q.where(Employee.unit == unit)
        if active is not None:
            q = q.where(Employee.active == (1 if active else 0))
        q = q.order_by(Employee.name)
        rows = s.scalars(q).all()
        return [{'id': r.id, 'name': r.name, 'unit': r.unit, 'active': r.active, 'funcao': (r.funcao or 'ATENDENTE')} for r in rows]
def create_employee(name, unit, active=True, funcao='ATENDENTE'):
    with SessionLocal() as s:
        e = Employee(name=name, unit=unit, active=1 if active else 0, funcao=funcao)
        s.add(e)
        s.commit()
        s.refresh(e)
        return e.id
def set_funcao_funcionario(nome, funcao):
    """Troca a funcao (ATENDENTE ou LIDER) da pessoa em TODAS as unidades dela.

    A tela de Funcionarios mostra uma linha por pessoa, e nao por unidade:
    trocar so um registro deixaria a mesma pessoa lider numa unidade e
    atendente na outra, sem ninguem ver.
    """
    funcao = str(funcao or '').strip().upper()
    if funcao not in ('ATENDENTE', 'LIDER'):
        raise ValueError("Funcao invalida. Use ATENDENTE ou LIDER.")
    alvo = _nome_chave(nome)
    if not alvo:
        raise ValueError("Informe o nome.")
    with SessionLocal() as s:
        ids = [e.id for e in s.scalars(select(Employee)).all()
               if _nome_chave(e.name) == alvo]
        if not ids:
            raise ValueError("Funcionario nao encontrado.")
        s.execute(update(Employee).where(Employee.id.in_(ids)).values(funcao=funcao))
        s.commit()
    return {'nome': (nome or '').strip(), 'funcao': funcao, 'unidades': len(ids)}
def historico_funcionario(nome):
    """Quantos dias a pessoa tem lancados (Hora a Hora como TMK ou lider, e
    Comparecimento), com o primeiro e o ultimo dia. A tela de Funcionarios
    usa para avisar antes de renomear. Em SQLite conta pelo jeito antigo."""
    alvo = (nome or '').strip()
    vazio = {'dias': 0, 'primeiro': '', 'ultimo': ''}
    if not alvo:
        return vazio
    if _eh_postgres():
        try:
            with engine.connect() as c:
                r = c.execute(text(
                    "WITH p AS (SELECT public.id_colaborador(:n) AS id), "
                    "d AS (SELECT a.data FROM agendamento_geral a, p "
                    "       WHERE p.id IS NOT NULL AND (a.colaborador_id = p.id OR a.lider_id = p.id) "
                    "      UNION SELECT c.data FROM comparecimentos c, p "
                    "       WHERE p.id IS NOT NULL AND c.colaborador_id = p.id) "
                    "SELECT count(*) AS n, to_char(min(data), 'DD/MM/YYYY') AS ini, "
                    "       to_char(max(data), 'DD/MM/YYYY') AS fim FROM d"),
                    {'n': alvo}).mappings().first()
            return {'dias': int(r['n'] or 0), 'primeiro': r['ini'] or '',
                    'ultimo': r['fim'] or ''}
        except Exception as e:
            print('[funcionario] historico falhou:', e, flush=True)
            return vazio
    return {'dias': contar_registros_funcionario(alvo), 'primeiro': '', 'ultimo': ''}
def deactivate_employee(eid):
    with SessionLocal() as s:
        s.execute(update(Employee).where(Employee.id == eid).values(active=0))
        s.commit()
def delete_employee_hard(eid):
    with SessionLocal() as s:
        s.execute(delete(Employee).where(Employee.id == eid))
        s.commit()
def _nome_chave(s):
    """Nome normalizado so para COMPARAR: sem espacos nas pontas e em maiusculas.
    Os acentos sao mantidos, entao ANDRE e ANDRE-com-acento continuam sendo
    nomes diferentes ate alguem mandar juntar os dois de proposito."""
    return (s or '').strip().upper()


def _soma_valor(a, b):
    """Soma dois valores lancados. Usada quando duas grafias viram uma pessoa so."""
    try:
        t = float(a or 0) + float(b or 0)
        return int(t) if t == int(t) else t
    except (TypeError, ValueError):
        return b


def _troca_chave(d, antigo, novo, pular_internos=False):
    """Troca a chave de um dicionario {NOME: numero}.
    Se o nome novo ja existir no mesmo dicionario, SOMA os dois valores —
    e assim que duas grafias da mesma pessoa viram um registro so."""
    if not isinstance(d, dict):
        return False
    novo_n = _nome_chave(novo)
    mudou = False
    for k in list(d.keys()):
        if pular_internos and isinstance(k, str) and k.startswith('__') and k.endswith('__'):
            continue
        if _nome_chave(k) != antigo:
            continue
        v = d.pop(k)
        destino = None
        for k2 in d:
            if _nome_chave(k2) == novo_n:
                destino = k2
                break
        if destino is None:
            d[novo] = v
        else:
            d[destino] = _soma_valor(d[destino], v)
        mudou = True
    return mudou


def contar_registros_funcionario(nome):
    """Em quantos dias essa pessoa aparece lancada. Serve so para avisar
    o usuario, antes dele confirmar a troca do nome."""
    alvo = _nome_chave(nome)
    if not alvo:
        return 0
    n = 0
    for a in _appts_lista():
        achou = False
        for r in (a['rows'] or []):
            if isinstance(r, dict) and (_nome_chave(r.get('name')) == alvo
                                        or _nome_chave(r.get('leader')) == alvo):
                achou = True
                break
        if not achou:
            cd = a['comparecimento_data']
            if isinstance(cd, dict):
                for k in cd:
                    if isinstance(k, str) and k.startswith('__') and k.endswith('__'):
                        continue
                    if _nome_chave(k) == alvo:
                        achou = True
                        break
                if not achou:
                    for mapa in ('__vendas__', '__punicoes__'):
                        sub = cd.get(mapa)
                        if isinstance(sub, dict) and any(_nome_chave(k) == alvo for k in sub):
                            achou = True
                            break
        if achou:
            n += 1
    return n

def renomear_funcionario(nome_antigo, nome_novo):
    """Troca o nome de uma pessoa em TODO o sistema, de uma vez so.

    O nome e a chave: se trocar so na lista de funcionarios, o historico dela
    (Hora a Hora, Comparecimento, vendas, punicoes, metas individuais e
    confirmacoes) fica preso no nome velho e some dos rankings.

    Se ja existir alguem com o nome novo, os dois viram uma pessoa so e os
    numeros sao somados — e esse o jeito de juntar ANDRE com ANDRE acentuado.
    """
    antigo = _nome_chave(nome_antigo)
    novo   = (nome_novo or '').strip()
    novo_n = _nome_chave(novo)
    if not antigo:
        raise ValueError("Informe o nome atual.")
    if not novo:
        raise ValueError("Informe o novo nome.")
    if len(novo) > 200:
        raise ValueError("Nome muito longo.")

    resumo = {'antigo': nome_antigo, 'novo': novo, 'juntou': False,
              'funcionarios': 0, 'dias': 0, 'metas': 0, 'confirmacoes': 0}

    with SessionLocal() as s:
        # ── 1) a lista de funcionarios ──────────────────────────────────────
        todos  = s.scalars(select(Employee)).all()
        meus   = [e for e in todos if _nome_chave(e.name) == antigo]
        outros = [e for e in todos if _nome_chave(e.name) == novo_n and e not in meus]
        if not meus:
            raise ValueError(f"Nao encontrei ninguem chamado '{nome_antigo}'.")
        if antigo != novo_n and outros:
            resumo['juntou'] = True

        ocupadas = {e.unit: e for e in outros}
        for e in meus:
            if e.unit in ocupadas:
                s.delete(e)          # a pessoa ja esta nessa unidade com o nome novo
            else:
                e.name = novo
                ocupadas[e.unit] = e
                resumo['funcionarios'] += 1

        # ── 2) Hora a Hora e Comparecimento (o nome vive dentro de cada dia) ─
        if _eh_postgres():
            # Le os dias pelas tabelas organizadas e regrava so os que mudam,
            # pelas funcoes do banco (gravar_dia / gravar_comparecimento), que
            # refazem as tabelas e a copia em JSON. Tudo na mesma transacao do
            # resto da troca: se algo falhar, nada muda.
            for a in _appts_lista():
                leader = a.get('leader') or ''
                linhas = a.get('rows') or []
                cd = a.get('comparecimento_data') or {}
                mudou_rows = False
                mudou_cd   = False

                if _nome_chave(leader) == antigo:
                    leader = novo
                    mudou_rows = True      # so para contar o dia como tocado

                for r in (linhas if isinstance(linhas, list) else []):
                    if not isinstance(r, dict):
                        continue
                    if _nome_chave(r.get('name')) == antigo:
                        r['name'] = novo
                        mudou_rows = True
                    if _nome_chave(r.get('leader')) == antigo:
                        r['leader'] = novo
                        mudou_rows = True

                if isinstance(cd, dict):
                    if _troca_chave(cd, antigo, novo, pular_internos=True):
                        mudou_cd = True
                    for mapa in ('__vendas__', '__punicoes__'):
                        if _troca_chave(cd.get(mapa), antigo, novo):
                            mudou_cd = True

                if mudou_rows:
                    s.execute(text("SELECT gravar_dia(:u, :d, :l, :r)"),
                              {'u': a['unit'], 'd': a['date'], 'l': leader,
                               'r': json.dumps(linhas, ensure_ascii=False)})
                if mudou_cd:
                    s.execute(text("SELECT gravar_comparecimento(:u, :d, :c)"),
                              {'u': a['unit'], 'd': a['date'],
                               'c': json.dumps(cd, ensure_ascii=False)})
                if mudou_rows or mudou_cd:
                    resumo['dias'] += 1
        else:
            for a in s.scalars(select(Appointment)).all():
                mudou_rows = False
                mudou_cd   = False

                if _nome_chave(a.leader) == antigo:
                    a.leader = novo
                    mudou_rows = True      # so para contar o dia como tocado

                linhas = _safe_json_loads(a.rows, [])
                for r in linhas:
                    if not isinstance(r, dict):
                        continue
                    if _nome_chave(r.get('name')) == antigo:
                        r['name'] = novo
                        mudou_rows = True
                    if _nome_chave(r.get('leader')) == antigo:
                        r['leader'] = novo
                        mudou_rows = True
                if mudou_rows:
                    a.rows = json.dumps(linhas, ensure_ascii=False)

                cd = _safe_json_loads(a.comparecimento_data, {})
                if isinstance(cd, dict):
                    if _troca_chave(cd, antigo, novo, pular_internos=True):
                        mudou_cd = True
                    for mapa in ('__vendas__', '__punicoes__'):
                        if _troca_chave(cd.get(mapa), antigo, novo):
                            mudou_cd = True
                    if mudou_cd:
                        a.comparecimento_data = json.dumps(cd, ensure_ascii=False)

                if mudou_rows or mudou_cd:
                    resumo['dias'] += 1

        # ── 3) metas individuais (ficam gravadas como bairro "@f:NOME") ─────
        alvo = '@f:' + novo
        for m in s.scalars(select(Meta)).all():
            b = m.bairro or ''
            if not b.startswith('@f:') or _nome_chave(b[3:]) != antigo:
                continue
            existe = s.scalar(select(Meta).where(and_(
                Meta.ano == m.ano, Meta.mes == m.mes,
                Meta.unidade == m.unidade, Meta.bairro == alvo
            )))
            if existe is not None and existe.id != m.id:
                s.delete(m)          # ja ha meta com o nome novo: fica a dela
            else:
                m.bairro = alvo
            resumo['metas'] += 1

        # ── 4) confirmacoes (coluna TMK) ────────────────────────────────────
        for c in s.scalars(select(Confirmacao)).all():
            if _nome_chave(c.tmk) == antigo:
                c.tmk = novo
                resumo['confirmacoes'] += 1

        s.commit()

    return resumo
# ---- Appointments -----------------------------------------------------------
def _appts_tabela(ini=None, fim=None, unit=None, date=None):
    """Os registros remontados pelo banco (funcao appt_periodo): Hora a Hora,
    Comparecimento, Leads, Acompanhamento e Fechamento vem das tabelas
    organizadas; o que nao estiver nelas vem do JSON, dentro do proprio banco.
    None = nao deu: quem chamou segue pelo jeito antigo."""
    if not _eh_postgres():
        return None
    try:
        with engine.connect() as c:
            linhas = c.execute(text(
                "SELECT id, unit, date, leader, rows, comparecimento_data "
                "  FROM appt_periodo(:i, :f, :u, :d)"),
                {'i': ini, 'f': fim, 'u': unit, 'd': date}).mappings().all()
        saida = []
        for r in linhas:
            rows = r['rows']
            comp = r['comparecimento_data']
            if isinstance(rows, str):
                rows = json.loads(rows)
            if isinstance(comp, str):
                comp = json.loads(comp)
            saida.append({'id': r['id'], 'unit': r['unit'], 'date': r['date'],
                          'leader': r['leader'] or '',
                          'rows': rows, 'comparecimento_data': comp})
        return saida
    except Exception as e:
        print('[appts] leitura pelas tabelas falhou, usando o JSON:', e, flush=True)
        return None
def _appts_lista(ini=None, fim=None, unit=None):
    """Registros de um periodo (fim NAO incluso) e/ou de uma unidade, ja
    abertos. Le pelas tabelas organizadas; se nao der, le o JSON como antes.
    Sem nenhum filtro, devolve tudo."""
    lidos = _appts_tabela(ini=ini, fim=fim, unit=unit)
    if lidos is not None:
        return lidos
    with SessionLocal() as s:
        q = select(Appointment)
        if unit is not None:
            q = q.where(Appointment.unit == unit)
        if ini is not None:
            q = q.where(Appointment.date >= ini)
        if fim is not None:
            q = q.where(Appointment.date < fim)
        q = q.order_by(Appointment.date, Appointment.id)
        return [_appt_to_dict(a) for a in s.scalars(q).all()]
def get_appointment(unit, date):
    lidos = _appts_tabela(unit=unit, date=date)
    if lidos is not None:
        return lidos[0] if lidos else None
    with SessionLocal() as s:
        a = s.scalar(select(Appointment).where(
            and_(Appointment.unit == unit, Appointment.date == date)
        ))
        return _appt_to_dict(a) if a else None
def get_appointments_by_date(date):
    lidos = _appts_tabela(date=date)
    if lidos is not None:
        return lidos
    with SessionLocal() as s:
        rows = s.scalars(select(Appointment).where(Appointment.date == date)).all()
        return [_appt_to_dict(r) for r in rows]
def get_appointments_by_month(year, month):
    start = f"{year:04d}-{month:02d}-01"
    if month == 12:
        end = f"{year + 1:04d}-01-01"
    else:
        end = f"{year:04d}-{month + 1:02d}-01"
    lidos = _appts_tabela(ini=start, fim=end)
    if lidos is not None:
        return lidos
    with SessionLocal() as s:
        rows = s.scalars(
            select(Appointment)
            .where(and_(Appointment.date >= start, Appointment.date < end))
            .order_by(Appointment.date)
        ).all()
        return [_appt_to_dict(r) for r in rows]
def get_appointments_by_year(year):
    """O ano inteiro: o "Ano" do Resumo Geral e do cartao de agendamentos."""
    return _appts_lista(ini='%04d-01-01' % year, fim='%04d-01-01' % (year + 1))

def periodos_com_dados():
    """Anos, meses e dias que tem lancamento, para os seletores Data, Mes e
    Ano do Resumo Geral: {'2026': {'8': [1, 2, 4, ...]}, ...}.
    Conta Hora a Hora, Comparecimento, Acompanhamento e Leads Recebidos, so
    ate hoje (horario de Brasilia). So leitura."""
    saida = {}

    def poe(d):
        try:
            a, m, dia = int(d[0:4]), int(d[5:7]), int(d[8:10])
        except (TypeError, ValueError):
            return
        lista = saida.setdefault(str(a), {}).setdefault(str(m), [])
        if dia not in lista:
            lista.append(dia)

    if _eh_postgres():
        try:
            with engine.connect() as c:
                linhas = c.execute(text(
                    "WITH d AS ("
                    "  SELECT data FROM agendamento_geral WHERE coalesce(total, 0) > 0"
                    "  UNION SELECT data FROM comparecimentos"
                    "  UNION SELECT data FROM acompanhamento_dia"
                    "        WHERE coalesce(agendamentos, 0) + coalesce(exames, 0) > 0"
                    "  UNION SELECT data FROM leads_recebidos"
                    "        WHERE coalesce(leads, 0) + coalesce(agendamentos, 0) > 0) "
                    "SELECT to_char(data, 'YYYY-MM-DD') FROM d "
                    " WHERE data <= (now() AT TIME ZONE 'America/Sao_Paulo')::date "
                    " ORDER BY 1")).all()
            for (d,) in linhas:
                poe(d)
            return saida
        except Exception as e:
            print('[periodos] leitura pelo banco falhou, usando o JSON:', e, flush=True)
            saida = {}
    hoje = datetime.now().strftime('%Y-%m-%d')
    for a in _appts_lista():
        d = str(a.get('date') or '')
        if d and d <= hoje and _appt_tem_dados(a):
            poe(d)
    for meses in saida.values():
        for m in meses:
            meses[m].sort()
    return saida
def meses_com_dados(ano, unit):
    """Meses do ano que ja tem algum numero lancado para essa unit.
    O Resumo Geral usa isso para pintar de amarelo os meses com dados."""
    campos = ('ag', 'ex', 'pa', 'du', 'ue', 'ca', 'ge', 'na')
    meses = set()
    for a in _appts_lista(ini='%04d-01-01' % ano, fim='%04d-01-01' % (ano + 1), unit=unit):
        try:
            mes = int(str(a['date'])[5:7])
        except (TypeError, ValueError):
            continue
        if mes in meses:
            continue
        for r in (a['rows'] or []):
            if not isinstance(r, dict):
                continue
            tem = False
            for k in campos:
                try:
                    if float(r.get(k) or 0) > 0:
                        tem = True
                        break
                except (TypeError, ValueError):
                    pass
            if tem:
                meses.add(mes)
                break
    return sorted(meses)
def meses_com_agendamentos(ano, unit):
    """Meses do ano em que essa unidade tem lancamento no Hora a Hora.
    Conta o mesmo que a tela conta: horario preenchido, inclusao ou
    comparecimento. Dia aberto e deixado em branco nao marca."""
    meses = set()
    for a in _appts_lista(ini='%04d-01-01' % ano, fim='%04d-01-01' % (ano + 1), unit=unit):
        try:
            mes = int(str(a['date'])[5:7])
        except (TypeError, ValueError):
            continue
        if mes in meses:
            continue
        tem = False
        for r in (a['rows'] or []):
            if not isinstance(r, dict):
                continue
            for v in (r.get('slots') or {}).values():
                try:
                    if float(v or 0) > 0:
                        tem = True
                        break
                except (TypeError, ValueError):
                    pass
            if tem:
                break
            try:
                if float(r.get('inclusao') or 0) > 0:
                    tem = True
                    break
            except (TypeError, ValueError):
                pass
        if not tem:
            cd = a['comparecimento_data']
            if isinstance(cd, dict):
                for k, v in cd.items():
                    if isinstance(k, str) and k.startswith('__') and k.endswith('__'):
                        continue
                    try:
                        if float(v or 0) > 0:
                            tem = True
                            break
                    except (TypeError, ValueError):
                        pass
        if tem:
            meses.add(mes)
    return sorted(meses)


def get_appointments_all():
    """Tudo que existe, do mais antigo ao mais novo.
    Usada pela API externa (Power BI), que puxa a base inteira e deixa o
    recorte de periodo para ser feito dentro do proprio Power BI."""
    return _appts_lista()
# ---- Inclusoes: leitura pela tabela organizada -------------------------------
# O banco mantem a tabela 'inclusoes' em dia a cada save (gatilho no
# appointments). Estas duas funcoes leem dela. Se nao der para ler -- dev em
# SQLite, onde a tabela nao existe, ou qualquer erro -- devolvem None e a rota
# segue pelo jeito antigo, o JSON. Nunca derrubam a tela.
def _eh_postgres():
    return DATABASE_URL.startswith('postgresql')


def get_inclusoes_dia(atendente, date):
    """As inclusoes de UMA atendente num dia, na ordem em que foram lancadas."""
    if not _eh_postgres():
        return None
    nome = (atendente or '').strip().upper()
    try:
        with engine.connect() as c:
            linhas = c.execute(text(
                "SELECT coalesce(nome, '')    AS nome, "
                "       coalesce(numero, '')  AS numero, "
                "       coalesce(unidade, '') AS unidade, "
                "       coalesce(horario, '') AS horario "
                "  FROM inclusoes "
                " WHERE data = CAST(:d AS date) AND atendente = :a "
                " ORDER BY id"), {'d': date, 'a': nome}).mappings().all()
        return [dict(r) for r in linhas]
    except Exception as e:
        print('[inclusoes] leitura pela tabela falhou, usando o JSON:', e, flush=True)
        return None


def get_inclusoes_mes(ano, mes):
    """Quantas inclusoes cada atendente fez, dia a dia, no mes."""
    if not _eh_postgres():
        return None
    ini = '%04d-%02d-01' % (ano, mes)
    fim = ('%04d-01-01' % (ano + 1)) if mes == 12 else ('%04d-%02d-01' % (ano, mes + 1))
    try:
        with engine.connect() as c:
            # separa tambem por unidade: o card mostra "Por unidade" e
            # quem lancou sem unidade ('' = SEM UNIDADE na tela)
            linhas = c.execute(text(
                "SELECT atendente, to_char(data, 'YYYY-MM-DD') AS data, "
                "       trim(coalesce(unidade, '')) AS unidade, count(*) AS total "
                "  FROM inclusoes "
                " WHERE data >= CAST(:i AS date) AND data < CAST(:f AS date) "
                "   AND coalesce(nome, '') <> '' "
                " GROUP BY atendente, data, trim(coalesce(unidade, '')) "
                " ORDER BY data, atendente"), {'i': ini, 'f': fim}).mappings().all()
        return [{'atendente': r['atendente'], 'data': r['data'],
                 'unidade': r['unidade'] or '',
                 'total': int(r['total'])} for r in linhas]
    except Exception as e:
        print('[inclusoes] rank pela tabela falhou, usando o JSON:', e, flush=True)
        return None
def get_fechamento_dia(date):
    """O Fechamento do dia remontado das tabelas organizadas (fechamento,
    fechamento_unidade, fechamento_canal, fechamento_sigla, fechamento_rank),
    no mesmo formato que a tela grava. None = nao deu: a rota usa o JSON."""
    if not _eh_postgres():
        return None
    try:
        with engine.connect() as c:
            v = c.execute(text("SELECT fechamento_json(CAST(:d AS date))"),
                          {'d': date}).scalar()
        if v is None:
            return None
        return v if isinstance(v, dict) else json.loads(v)
    except Exception as e:
        print('[fechamento] leitura pela tabela falhou, usando o JSON:', e, flush=True)
        return None


def get_leads_dia(unit, date):
    """As linhas de UMA tela de Leads num dia, remontadas das tabelas
    organizadas (leads_colaborador_dia, leads_recebidos, leads_hxh_dia/hora).
    unit: 'LEADS::PARÁ', 'LEADSAG::GERAL' ou 'LEADSHH::GERAL'.
    None = nao deu, ou o dia nao esta la: a rota usa o JSON."""
    if not _eh_postgres():
        return None
    try:
        with engine.connect() as c:
            v = c.execute(text("SELECT leads_json(:u, CAST(:d AS date))"),
                          {'u': unit, 'd': date}).scalar()
        if v is None:
            return None
        return v if isinstance(v, list) else json.loads(v)
    except Exception as e:
        print('[leads] leitura pela tabela falhou, usando o JSON:', e, flush=True)
        return None


def _get_leads_periodo(prefixo, ini, fim):
    """Varios dias de uma vez (fim NAO incluso), no mesmo formato de
    get_appointments_by_month: [{'unit', 'date', 'rows'}]. None = use o JSON."""
    if not _eh_postgres():
        return None
    try:
        with engine.connect() as c:
            linhas = c.execute(text(
                "SELECT unit, to_char(data, 'YYYY-MM-DD') AS date, rows "
                "  FROM leads_json_periodo(:p, CAST(:i AS date), CAST(:f AS date))"),
                {'p': prefixo, 'i': ini, 'f': fim}).mappings().all()
        saida = []
        for r in linhas:
            rows = r['rows']
            if not isinstance(rows, list):
                rows = json.loads(rows) if rows else []
            saida.append({'unit': r['unit'], 'date': r['date'], 'rows': rows})
        return saida
    except Exception as e:
        print('[leads] periodo pela tabela falhou, usando o JSON:', e, flush=True)
        return None


def get_leads_mes(prefixo, ano, mes):
    """O mes inteiro de uma tela de Leads. prefixo: 'LEADS::' (todas as
    unidades), 'LEADSAG::GERAL' ou 'LEADSHH::GERAL'."""
    try:
        ano, mes = int(ano), int(mes)
        if not (1 <= mes <= 12):
            return None
    except (TypeError, ValueError):
        return None
    ini = '%04d-%02d-01' % (ano, mes)
    fim = ('%04d-01-01' % (ano + 1)) if mes == 12 else ('%04d-%02d-01' % (ano, mes + 1))
    return _get_leads_periodo(prefixo, ini, fim)


def get_leads_data(prefixo, date):
    """Um dia so, de todas as unidades do prefixo."""
    from datetime import timedelta
    try:
        dia = datetime.strptime(date, '%Y-%m-%d')
    except (TypeError, ValueError):
        return None
    return _get_leads_periodo(prefixo, date,
                              (dia + timedelta(days=1)).strftime('%Y-%m-%d'))


def get_acomp_dia(date):
    """O Acompanhamento Unidades de um dia, remontado da tabela organizada
    (acompanhamento_dia). None = nao deu, ou o dia nao esta la: a rota usa o JSON."""
    if not _eh_postgres():
        return None
    try:
        with engine.connect() as c:
            v = c.execute(text("SELECT acomp_json(CAST(:d AS date))"),
                          {'d': date}).scalar()
        if v is None:
            return None
        return v if isinstance(v, list) else json.loads(v)
    except Exception as e:
        print('[acomp] leitura pela tabela falhou, usando o JSON:', e, flush=True)
        return None


def get_acomp_mes(ano, mes):
    """Todos os dias do mes: [{'date', 'rows'}]. None = use o JSON."""
    if not _eh_postgres():
        return None
    try:
        ano, mes = int(ano), int(mes)
        if not (1 <= mes <= 12):
            return None
    except (TypeError, ValueError):
        return None
    ini = '%04d-%02d-01' % (ano, mes)
    fim = ('%04d-01-01' % (ano + 1)) if mes == 12 else ('%04d-%02d-01' % (ano, mes + 1))
    try:
        with engine.connect() as c:
            linhas = c.execute(text(
                "SELECT to_char(data, 'YYYY-MM-DD') AS date, rows "
                "  FROM acomp_json_periodo(CAST(:i AS date), CAST(:f AS date))"),
                {'i': ini, 'f': fim}).mappings().all()
        saida = []
        for r in linhas:
            rows = r['rows']
            if not isinstance(rows, list):
                rows = json.loads(rows) if rows else []
            saida.append({'date': r['date'], 'rows': rows})
        return saida
    except Exception as e:
        print('[acomp] mes pela tabela falhou, usando o JSON:', e, flush=True)
        return None
def _grava_pelo_banco(sql, params, onde):
    """Fase 2: grava pelas funcoes do banco (gravar_dia, gravar_comparecimento,
    apagar_dia). Elas escrevem as tabelas organizadas sem engolir erro e
    guardam a copia no JSON. True = gravou. False = nao deu: quem chamou grava
    do jeito antigo, entao nenhum salvamento se perde."""
    if not _eh_postgres():
        return False
    try:
        with engine.begin() as c:
            c.execute(text(sql), params)
        return True
    except Exception as e:
        print('[gravar] %s pelo banco falhou, gravando do jeito antigo:' % onde, e, flush=True)
        return False
def upsert_appointment(unit, date, leader, rows_list):
    payload = json.dumps(rows_list, ensure_ascii=False)
    if _grava_pelo_banco("SELECT gravar_dia(:u, :d, :l, :r)",
                         {'u': unit, 'd': date, 'l': leader, 'r': payload}, 'dia'):
        return
    with SessionLocal() as s:
        existing = s.scalar(select(Appointment).where(
            and_(Appointment.unit == unit, Appointment.date == date)
        ))
        if existing:
            s.execute(
                update(Appointment)
                .where(and_(Appointment.unit == unit, Appointment.date == date))
                .values(leader=leader, rows=payload)
            )
        else:
            s.add(Appointment(unit=unit, date=date, leader=leader, rows=payload))
        s.commit()
def update_comparecimento(unit, date, comparecimento_data):
    payload = json.dumps(comparecimento_data, ensure_ascii=False)
    if _grava_pelo_banco("SELECT gravar_comparecimento(:u, :d, :c)",
                         {'u': unit, 'd': date, 'c': payload}, 'comparecimento'):
        return
    with SessionLocal() as s:
        s.execute(
            update(Appointment)
            .where(and_(Appointment.unit == unit, Appointment.date == date))
            .values(comparecimento_data=payload)
        )
        s.commit()
def clear_appointment(unit, date):
    if _grava_pelo_banco("SELECT apagar_dia(:u, :d)",
                         {'u': unit, 'd': date}, 'apagar'):
        return
    with SessionLocal() as s:
        s.execute(delete(Appointment).where(
            and_(Appointment.unit == unit, Appointment.date == date)
        ))
        s.commit()
# ---- Role management --------------------------------------------------------
def set_user_role(user_id, role):
    allowed = ('agendamento', 'confirmacao', 'ambos', 'all', 'admin',
               'personalizado', 'visual')
    if role not in allowed:
        raise ValueError(f'Role invalido. Use: {allowed}')
    with SessionLocal() as s:
        s.execute(update(User).where(User.id == user_id).values(role=role))
        s.commit()
# ---- Confirmacoes -----------------------------------------------------------
def _conf_to_dict(c):
    return {
        'id': c.id, 'atendente': c.atendente or '', 'mes': c.mes, 'data_str': c.data_str,
        'cliente': c.cliente, 'tmk': c.tmk, 'unidade': c.unidade,
        'horario': c.horario, 'contato': c.contato, 'flag': c.flag,
        'observacao': c.observacao or '',
        'cores': _cores_le(c.cores),
        'created_at': c.created_at,
    }
# Cor das caixas (igual ao balde do Excel). Mora numa coluna so, em JSON:
# {"cliente":"#ffd966","flag":"#f4cccc"}. Caixa sem cor nao entra.
CORES_CAMPOS = ('mes', 'data_str', 'cliente', 'tmk', 'unidade', 'horario',
                'contato', 'flag', 'observacao')
_COR_RE = re.compile(r'^#[0-9a-f]{6}$')
def _cores_le(v):
    if isinstance(v, dict):
        d = v
    else:
        try:
            d = json.loads(v or '{}')
        except (TypeError, ValueError):
            return {}
    if not isinstance(d, dict):
        return {}
    return {k: str(c).lower() for k, c in d.items()
            if k in CORES_CAMPOS and _COR_RE.match(str(c).lower())}
def _cores_txt(d):
    return json.dumps(d, sort_keys=True, separators=(',', ':')) if d else ''
def get_confirmacoes(mes=None, data_str=None, tmk=None, atendente=None):
    with SessionLocal() as s:
        # Linhas com posicao escolhida vem primeiro, nessa posicao; as que nunca
        # foram arrastadas (ordem vazia) seguem por horario, como sempre foi.
        q = select(Confirmacao).order_by(
            Confirmacao.data_str,
            Confirmacao.ordem.is_(None), Confirmacao.ordem,
            Confirmacao.horario, Confirmacao.id)
        if atendente:
            q = q.where(Confirmacao.atendente == atendente)
        if mes:
            q = q.where(Confirmacao.mes == mes)
        if data_str:
            q = q.where(Confirmacao.data_str == data_str)
        if tmk:
            q = q.where(Confirmacao.tmk.ilike(f'%{tmk}%'))
        return [_conf_to_dict(r) for r in s.scalars(q).all()]
def create_confirmacao(data):
    with SessionLocal() as s:
        c = Confirmacao(**{k: v for k, v in data.items() if k in
            ('atendente','mes','data_str','cliente','tmk','unidade','horario','contato','flag','observacao')})
        if data.get('cores'):
            c.cores = _cores_txt(_cores_le(data.get('cores')))
        s.add(c)
        s.commit()
        s.refresh(c)
        return c.id
def update_confirmacao(cid, data):
    allowed = ('atendente','mes','data_str','cliente','tmk','unidade','horario','contato','flag','observacao')
    vals = {k: v for k, v in data.items() if k in allowed}
    if not vals:
        return
    with SessionLocal() as s:
        s.execute(update(Confirmacao).where(Confirmacao.id == cid).values(**vals))
        s.commit()
def pinta_confirmacoes(grupos):
    """Pinta (ou tira a cor de) varias caixas de uma vez.
    grupos: [{"cor": "#ffd966" ou "" para tirar, "campo": "cliente", "ids": [1, 2]}]
    So mexe na cor: nenhum dado da confirmacao e tocado. Cada linha e lida e
    gravada travada (FOR UPDATE), entao duas pessoas pintando caixas diferentes
    da mesma linha ao mesmo tempo nao apagam a cor uma da outra.
    Devolve quantas linhas mudaram."""
    novo = {}
    for g in grupos or []:
        if not isinstance(g, dict):
            raise ValueError('Grupo inválido.')
        campo = g.get('campo')
        cor = str(g.get('cor') or '').strip().lower()
        if campo not in CORES_CAMPOS:
            raise ValueError('Coluna inválida.')
        if cor and not _COR_RE.match(cor):
            raise ValueError('Cor inválida.')
        ids = g.get('ids')
        if not isinstance(ids, list):
            raise ValueError('ids inválidos.')
        for x in ids:
            try:
                novo.setdefault(int(x), {})[campo] = cor
            except (TypeError, ValueError):
                raise ValueError('ids inválidos.')
    if not novo:
        return 0
    todos = list(novo)
    n = 0
    with SessionLocal() as s:
        for p in range(0, len(todos), 1000):
            q = (select(Confirmacao).where(Confirmacao.id.in_(todos[p:p + 1000]))
                 .order_by(Confirmacao.id).with_for_update())
            for c in s.scalars(q).all():
                d = _cores_le(c.cores)
                for campo, cor in novo[c.id].items():
                    if cor:
                        d[campo] = cor
                    else:
                        d.pop(campo, None)
                t = _cores_txt(d)
                if t != (c.cores or ''):
                    c.cores = t
                    n += 1
        s.commit()
    return n
def delete_confirmacao(cid):
    with SessionLocal() as s:
        s.execute(delete(Confirmacao).where(Confirmacao.id == cid))
        s.commit()
def reordenar_confirmacoes(ids):
    """Grava a posicao das linhas na sequencia recebida (1, 2, 3...).
    So muda a ordem de exibicao — nenhum dado da confirmacao e tocado."""
    with SessionLocal() as s:
        for i, cid in enumerate(ids, start=1):
            s.execute(update(Confirmacao).where(Confirmacao.id == cid).values(ordem=i))
        s.commit()
def bulk_insert_confirmacoes(rows):
    with SessionLocal() as s:
        for r in rows:
            c = Confirmacao(**{k: v for k, v in r.items() if k in
                ('atendente','mes','data_str','cliente','tmk','unidade','horario','contato','flag','observacao')})
            s.add(c)
        s.commit()
def clear_confirmacoes_dia(data_str, atendente=None):
    with SessionLocal() as s:
        q = delete(Confirmacao).where(Confirmacao.data_str == data_str)
        if atendente:
            q = q.where(Confirmacao.atendente == atendente)
        s.execute(q)
        s.commit()
def versao_confirmacoes(data_str, atendente=None):
    """Uma "impressao digital" do dia: quantas linhas e um resumo de TUDO que
    esta nelas. A tela pergunta isto a cada 2 segundos; so quando muda e que
    ela baixa a lista inteira de novo. Assim o tempo real nao pesa.
    """
    import hashlib
    if _eh_postgres():
        sql = ("SELECT count(*) AS n, md5(coalesce(string_agg(concat_ws('|', id, mes, "
               "data_str, cliente, tmk, unidade, horario, contato, flag, observacao, "
               "ordem, atendente, cores), chr(10) ORDER BY id), '')) AS v "
               "FROM confirmacoes WHERE data_str = :d"
               + (" AND atendente = :a" if atendente else ""))
        try:
            with engine.connect() as c:
                r = c.execute(text(sql), {'d': data_str, 'a': atendente}).mappings().first()
            return {'n': int(r['n'] or 0), 'v': r['v'] or ''}
        except Exception as e:
            print('[confirmacao] versao pelo banco falhou:', e, flush=True)
    linhas = get_confirmacoes(data_str=data_str, atendente=atendente)
    h = hashlib.md5(json.dumps(linhas, ensure_ascii=False, sort_keys=True).encode('utf-8'))
    return {'n': len(linhas), 'v': h.hexdigest()}
# ---- Metas ------------------------------------------------------------------
def _meta_to_dict(m):
    return {
        'id': m.id, 'ano': m.ano, 'mes': m.mes,
        'unidade': m.unidade, 'bairro': m.bairro or '',
        'meta_agend': m.meta_agend or 0,
        'meta_comp': m.meta_comp or 0,
        'meta_comp_dia': m.meta_comp_dia or 0,
        'meta_dia': m.meta_dia or 0,
        'meta_hora': m.meta_hora or 0,
        'meta_conv': m.meta_conv or 0,
        'updated_at': m.updated_at or '',
    }
def get_metas(ano, mes):
    """Retorna todas as metas de um mês/ano (todas as unidades e bairros)."""
    with SessionLocal() as s:
        rows = s.scalars(
            select(Meta).where(and_(Meta.ano == ano, Meta.mes == mes))
        ).all()
        return [_meta_to_dict(r) for r in rows]
def upsert_meta(ano, mes, unidade, bairro, meta_agend, meta_comp, meta_conv):
    """Cria ou atualiza a meta de uma unidade/bairro para um mês/ano."""
    bairro = bairro or ''
    now = datetime.utcnow().isoformat()
    with SessionLocal() as s:
        existing = s.scalar(select(Meta).where(and_(
            Meta.ano == ano, Meta.mes == mes,
            Meta.unidade == unidade, Meta.bairro == bairro
        )))
        if existing:
            s.execute(
                update(Meta).where(Meta.id == existing.id).values(
                    meta_agend=meta_agend, meta_comp=meta_comp,
                    meta_conv=meta_conv, updated_at=now
                )
            )
        else:
            s.add(Meta(
                ano=ano, mes=mes, unidade=unidade, bairro=bairro,
                meta_agend=meta_agend, meta_comp=meta_comp,
                meta_conv=meta_conv, updated_at=now
            ))
        s.commit()
def bulk_upsert_metas(ano, mes, metas_list):
    """Salva varias metas de uma vez (unidade, bairro e os cinco campos de meta)."""
    now = datetime.utcnow().isoformat()
    with SessionLocal() as s:
        for m in metas_list:
            unidade = m.get('unidade', '')
            bairro  = m.get('bairro', '') or ''
            if not unidade:
                continue
            ag      = int(m.get('meta_agend') or 0)
            comp    = int(m.get('meta_comp') or 0)
            compdia = float(m.get('meta_comp_dia') or 0)
            dia     = float(m.get('meta_dia') or 0)
            hora    = float(m.get('meta_hora') or 0)
            conv    = int(m.get('meta_conv') or 0)
            existing = s.scalar(select(Meta).where(and_(
                Meta.ano == ano, Meta.mes == mes,
                Meta.unidade == unidade, Meta.bairro == bairro
            )))
            if existing:
                s.execute(
                    update(Meta).where(Meta.id == existing.id).values(
                        meta_agend=ag, meta_comp=comp, meta_comp_dia=compdia,
                        meta_dia=dia, meta_hora=hora, meta_conv=conv, updated_at=now
                    )
                )
            else:
                s.add(Meta(
                    ano=ano, mes=mes, unidade=unidade, bairro=bairro,
                    meta_agend=ag, meta_comp=comp, meta_comp_dia=compdia,
                    meta_dia=dia, meta_hora=hora, meta_conv=conv, updated_at=now
                ))
        s.commit()
# ---- Faltas e Advertencias --------------------------------------------------
# Duas tabelas novas: 'flags' (os motivos, com cor e tipo) e 'ocorrencias'
# (um registro por pessoa por dia). O tipo da flag e o que liga esta tela ao
# Acompanhamento TMK: adv, falta, atestado — ou vazio, para motivos que nao
# contam em nenhuma das tres colunas de la (folga, dispensado, suspensao).
class Flag(Base):
    __tablename__ = 'flags'
    id    = Column(Integer, primary_key=True, autoincrement=True)
    nome  = Column(String(80), nullable=False)
    icone = Column(String(8), default='')
    bg    = Column(String(16), default='#1e7a46')   # fundo da pilula
    fg    = Column(String(16), default='#eafaf0')   # cor do texto
    tipo  = Column(String(12), default='')          # adv | falta | atestado | ''
    ordem = Column(Integer, default=0)
    __table_args__ = (
        Index('idx_flag_ordem', 'ordem'),
    )


class Ocorrencia(Base):
    __tablename__ = 'ocorrencias'
    id      = Column(Integer, primary_key=True, autoincrement=True)
    data     = Column(String(10), nullable=False)   # inicio, YYYY-MM-DD
    data_fim = Column(String(10), default='')       # fim do periodo; vazio = um dia so
    lider   = Column(String(200), default='')
    tmk     = Column(String(200), default='')
    flag_id = Column(Integer, default=0)
    obs     = Column(Text, default='')
    updated_at = Column(String(40), default='')
    __table_args__ = (
        Index('idx_ocor_data', 'data'),
        Index('idx_ocor_tmk', 'tmk'),
    )


# As oito da planilha, com a mesma cor e ja classificadas.
FLAGS_PADRAO = [
    ('FOLGA',                        '✅', '#1e7a46', '#eafaf0', '',         1),
    ('FALTA SEM JUSTIFICATIVA',      '❌', '#b3313c', '#ffecec', 'falta',    2),
    ('ATESTADO',                     '✅', '#2f8f55', '#eafaf0', 'atestado', 3),
    ('DECLARACAO DE COMPARECIMENTO', '✅', '#2f8f55', '#eafaf0', 'atestado', 4),
    ('ADVERTENCIA',                  '⚠',  '#f2c4c7', '#8c2f38', 'adv',      5),
    ('ADVERTENCIA VERBAL',           '',        '#f7e6a8', '#7a5c12', 'adv',      6),
    ('DISPENSADO',                   '',        '#dff0c8', '#4a6b1f', '',         7),
    ('SUSPENSAO',                    '',        '#c0392b', '#ffecec', '',         8),
]


def ensure_default_flags():
    """Semeia os motivos que ja existiam na planilha, se a tabela estiver vazia."""
    try:
        with SessionLocal() as s:
            if s.scalar(select(func.count(Flag.id))) == 0:
                for nome, ic, bg, fg, tipo, ordem in FLAGS_PADRAO:
                    s.add(Flag(nome=nome, icone=ic, bg=bg, fg=fg,
                               tipo=tipo, ordem=ordem))
                s.commit()
                print("[init] Flags de ocorrencia padrao criadas.")
    except Exception as e:
        print("ERRO AO CRIAR FLAGS PADRAO:", e)


def _flag_to_dict(f):
    return {'id': f.id, 'nome': f.nome, 'icone': f.icone or '',
            'bg': f.bg or '#1e7a46', 'fg': f.fg or '#eafaf0',
            'tipo': f.tipo or '', 'ordem': f.ordem or 0}


def get_flags():
    with SessionLocal() as s:
        rows = s.scalars(select(Flag).order_by(Flag.ordem, Flag.id)).all()
        return [_flag_to_dict(r) for r in rows]


def create_flag(nome, bg, fg, icone='', tipo=''):
    nome = (nome or '').strip().upper()
    if not nome:
        raise ValueError("Informe o nome do motivo.")
    if len(nome) > 80:
        raise ValueError("Nome muito longo.")
    if tipo not in ('', 'adv', 'falta', 'atestado'):
        tipo = ''
    with SessionLocal() as s:
        if s.scalar(select(Flag).where(func.lower(Flag.nome) == nome.lower())):
            raise ValueError("Ja existe um motivo com esse nome.")
        prox = (s.scalar(select(func.max(Flag.ordem))) or 0) + 1
        f = Flag(nome=nome, icone=(icone or '')[:8], bg=bg or '#1e7a46',
                 fg=fg or '#eafaf0', tipo=tipo, ordem=prox)
        s.add(f)
        s.commit()
        s.refresh(f)
        return _flag_to_dict(f)


def update_flag(fid, dados):
    """Muda nome, cor, icone ou tipo de um motivo que ja existe."""
    with SessionLocal() as s:
        f = s.scalar(select(Flag).where(Flag.id == fid))
        if not f:
            raise ValueError("Motivo nao encontrado.")
        if 'nome' in dados:
            nome = (dados['nome'] or '').strip().upper()
            if nome:
                f.nome = nome[:80]
        if 'bg' in dados:    f.bg = (dados['bg'] or '')[:16] or f.bg
        if 'fg' in dados:    f.fg = (dados['fg'] or '')[:16] or f.fg
        if 'icone' in dados: f.icone = (dados['icone'] or '')[:8]
        if 'tipo' in dados and dados['tipo'] in ('', 'adv', 'falta', 'atestado'):
            f.tipo = dados['tipo']
        s.commit()
        s.refresh(f)
        return _flag_to_dict(f)


def count_ocorrencias_flag(fid):
    with SessionLocal() as s:
        return s.scalar(select(func.count(Ocorrencia.id)).where(
            Ocorrencia.flag_id == fid)) or 0


def delete_flag(fid):
    """Apaga o motivo. Os registros que o usavam ficam sem motivo (flag_id 0),
    em vez de sumirem junto."""
    with SessionLocal() as s:
        s.execute(update(Ocorrencia).where(Ocorrencia.flag_id == fid)
                  .values(flag_id=0))
        s.execute(delete(Flag).where(Flag.id == fid))
        s.commit()


def _ocor_to_dict(o):
    return {'id': o.id, 'data': o.data, 'fim': (o.data_fim or o.data),
            'lider': o.lider or '', 'tmk': o.tmk or '',
            'flag_id': o.flag_id or 0, 'obs': o.obs or ''}

def get_ocorrencias(ano=None, mes=None, dia=None):
    """Todos os registros que ENCOSTAM no periodo pedido, nao so os que comecam
    nele. Um atestado de 28/10 a 03/11 aparece tanto em outubro quanto em
    novembro, porque a pessoa esteve fora nos dois meses.

    Sem mes, pega o ano inteiro. Sem ano, pega tudo o que ja foi lancado."""
    if not ano:
        ini, fim = '0000-01-01', '9999-12-31'
    elif not mes:
        ini = '%04d-01-01' % ano
        fim = '%04d-12-31' % ano
    elif dia:
        ini = fim = '%04d-%02d-%02d' % (ano, mes, dia)
    else:
        ini = '%04d-%02d-01' % (ano, mes)
        fim = '%04d-%02d-31' % (ano, mes)
    with SessionLocal() as s:
        rows = s.scalars(
            select(Ocorrencia)
            .where(and_(
                Ocorrencia.data <= fim,
                func.coalesce(func.nullif(Ocorrencia.data_fim, ''),
                              Ocorrencia.data) >= ini))
            .order_by(Ocorrencia.data, Ocorrencia.tmk, Ocorrencia.id)
        ).all()
        return [_ocor_to_dict(r) for r in rows]


def meses_com_ocorrencias(ano):
    """Meses do ano que tem alguma ocorrencia. Conta o periodo inteiro, nao so
    o dia de inicio: um atestado de 28/12 a 03/01 marca dezembro e janeiro."""
    ini = '%04d-01-01' % ano
    fim = '%04d-12-31' % ano
    with SessionLocal() as s:
        linhas = s.execute(
            select(Ocorrencia.data, Ocorrencia.data_fim).where(and_(
                Ocorrencia.data <= fim,
                func.coalesce(func.nullif(Ocorrencia.data_fim, ''),
                              Ocorrencia.data) >= ini))
        ).all()
    meses = set()
    for d, df in linhas:
        a = (d or '')[:7]
        b = (df or d or '')[:7]
        if not a:
            continue
        if b < a:
            b = a
        for m in range(1, 13):
            k = '%04d-%02d' % (ano, m)
            if a <= k <= b:
                meses.add(m)
    return sorted(meses)


def upsert_ocorrencia(dados):
    """Cria (sem id) ou atualiza (com id) um registro. Devolve o registro."""
    now = datetime.utcnow().isoformat()
    # id provisorio da tela ('n1', 'n2'...) nao e id de banco: vale como registro novo
    try:
        oid = int(dados.get('id') or 0)
    except (TypeError, ValueError):
        oid = 0
    data = (dados.get('data') or '').strip()
    if not re.match(r'^\d{4}-\d{2}-\d{2}$', data):
        raise ValueError("Data invalida. Use YYYY-MM-DD.")
    fim = (dados.get('fim') or '').strip()
    if not re.match(r'^\d{4}-\d{2}-\d{2}$', fim) or fim < data:
        fim = data              # sem fim valido, vale um dia so
    tmk   = (dados.get('tmk') or '').strip()
    lider = (dados.get('lider') or '').strip().upper()
    obs   = (dados.get('obs') or '')[:500]
    try:
        flag_id = int(dados.get('flag_id') or 0)
    except (TypeError, ValueError):
        flag_id = 0

    with SessionLocal() as s:
        o = s.scalar(select(Ocorrencia).where(Ocorrencia.id == oid)) if oid else None
        if o is None:
            o = Ocorrencia(data=data, data_fim=fim, lider=lider, tmk=tmk,
                           flag_id=flag_id, obs=obs, updated_at=now)
            s.add(o)
        else:
            o.data = data
            o.data_fim = fim
            o.lider = lider
            o.tmk = tmk
            o.flag_id = flag_id
            o.obs = obs
            o.updated_at = now
        s.commit()
        s.refresh(o)
        return _ocor_to_dict(o)


def delete_ocorrencia(oid):
    with SessionLocal() as s:
        s.execute(delete(Ocorrencia).where(Ocorrencia.id == oid))
        s.commit()


def _dias_do_periodo(ini, fim, ano, mes, dia=None):
    """Abre o intervalo dia a dia e devolve so os dias que caem no mes pedido.
    Um atestado de 28/10 a 03/11 devolve [28,29,30,31] quando o mes e outubro,
    e [1,2,3] quando e novembro. O teto de 400 voltas e uma trava contra
    periodo absurdo digitado errado."""
    from datetime import timedelta
    try:
        d = datetime.strptime(ini, '%Y-%m-%d').date()
        f = datetime.strptime(fim or ini, '%Y-%m-%d').date()
    except (TypeError, ValueError):
        return []
    if f < d:
        f = d
    out = []
    voltas = 0
    while d <= f and voltas < 400:
        if d.year == ano and d.month == mes and (not dia or d.day == dia):
            out.append(d.day)
        d += timedelta(days=1)
        voltas += 1
    return out

def ocorrencias_por_tmk(ano, mes, dia=None):
    """Para o Acompanhamento TMK: {NOME: {'adv':[dias], 'falta':[...],
    'atestado':[...]}}. So entram as flags que tem tipo. O periodo e aberto
    dia a dia aqui, entao um atestado de 6 dias conta 6 dias."""
    tipos = {}
    for f in get_flags():
        if f['tipo']:
            tipos[f['id']] = f['tipo']
    saida = {}
    for o in get_ocorrencias(ano, mes, dia):
        tipo = tipos.get(o['flag_id'])
        nome = (o['tmk'] or '').strip()
        if not tipo or not nome:
            continue
        p = saida.setdefault(nome, {'adv': [], 'falta': [], 'atestado': []})
        for d in _dias_do_periodo(o.get('data'), o.get('fim'), ano, mes, dia):
            if d not in p[tipo]:
                p[tipo].append(d)
    for p in saida.values():
        for k in p:
            p[k].sort()
    return saida
# ---- Estatísticas públicas (para a landing) ---------------------------------
_STATS_CACHE = {'t': 0.0, 'v': None}
def get_stats_publicas():
    """Retorna os totais gerais (todos os tempos) para exibir na landing pública:
    leads recebidos, agendamentos feitos e comparecimentos.
    Não expõe nenhum dado individual — apenas os 3 totais somados.
    Guarda a conta por 5 minutos: a landing e publica e soma a base inteira."""
    import time
    agora = time.time()
    if _STATS_CACHE['v'] is not None and agora - _STATS_CACHE['t'] < 300:
        return dict(_STATS_CACHE['v'])
    LEADS_PREFIX = "LEADS::"
    # ANTIGOS não entra no total de leads
    LEAD_KEYS = ['wbp_lead', 'vbot_lead', 'mkt_lead', 'whats_lead', 'mabe_lead']
    total_leads = 0
    total_agend = 0
    total_comp = 0
    for a in _appts_lista():
        unit = a['unit'] or ''
        rows_list = a['rows'] or []
        if unit.startswith(LEADS_PREFIX):
            # Linhas de leads: soma as chaves de lead de cada pessoa
            for r in rows_list:
                lead_data = (r.get('lead') or {}) if isinstance(r, dict) else {}
                total_leads += sum(int(lead_data.get(k) or 0) for k in LEAD_KEYS)
        else:
            # Agendamentos normais: soma os slots das pessoas com nome
            for r in rows_list:
                if isinstance(r, dict) and (r.get('name') or '').strip():
                    slots = r.get('slots') or {}
                    for v in slots.values():
                        try:
                            total_agend += int(v or 0)
                        except (ValueError, TypeError):
                            pass
            # Comparecimentos: soma comparecimento_data (ignora __bairros__)
            comp_data = a['comparecimento_data'] or {}
            for k, v in comp_data.items():
                if k == '__bairros__':
                    continue
                try:
                    total_comp += int(v or 0)
                except (ValueError, TypeError):
                    pass
    v = {'leads': total_leads, 'agendamentos': total_agend, 'comparecimentos': total_comp}
    _STATS_CACHE['t'] = agora
    _STATS_CACHE['v'] = v
    return dict(v)
# ---- Leads Recebidos: LOCAL e AGENCIA ---------------------------------------
LOCAIS_PADRAO = ['AMAZONAS', 'PARÁ', 'MARANHÃO', 'CEARÁ', 'AÇÃO',
                 'GERAL', 'MABE', 'RD CONVERSAS']
AGENCIAS_PADRAO = ['VBOT', 'LP', 'WBP', 'TIK TOK', 'MKT INTERNO',
                   'GERAÇÃO DE LEADS', 'CAMP WHATS', 'AÇÃO']
def ensure_default_lead_opcoes():
    """Semeia os locais e agencias que ja existiam na planilha."""
    try:
        with SessionLocal() as s:
            if s.scalar(select(func.count(LeadOpcao.id))) == 0:
                for i, nome in enumerate(LOCAIS_PADRAO, start=1):
                    s.add(LeadOpcao(tipo='local', nome=nome, ordem=i))
                for i, nome in enumerate(AGENCIAS_PADRAO, start=1):
                    s.add(LeadOpcao(tipo='agencia', nome=nome, ordem=i))
                s.commit()
                print("[init] Locais e agencias padrao criados.")
    except Exception as e:
        print("ERRO AO CRIAR LOCAIS/AGENCIAS PADRAO:", e)
def get_lead_opcoes(tipo=None):
    with SessionLocal() as s:
        q = select(LeadOpcao)
        if tipo:
            q = q.where(LeadOpcao.tipo == tipo)
        q = q.order_by(LeadOpcao.tipo, LeadOpcao.ordem, LeadOpcao.id)
        rows = s.scalars(q).all()
        return [{'id': r.id, 'tipo': r.tipo, 'nome': r.nome, 'ordem': r.ordem or 0} for r in rows]
def get_lead_opcoes_mapa():
    """{'local': [...], 'agencia': [...]} — pronto pro front."""
    mapa = {'local': [], 'agencia': []}
    for o in get_lead_opcoes():
        mapa.setdefault(o['tipo'], []).append(o['nome'])
    return mapa
def create_lead_opcao(tipo, nome):
    tipo = (tipo or '').strip().lower()
    nome = (nome or '').strip().upper()
    if tipo not in ('local', 'agencia', 'localhh'):
        raise ValueError("Tipo invalido. Use 'local', 'agencia' ou 'localhh'.")
    if not nome:
        raise ValueError("Informe o nome.")
    if len(nome) > 120:
        raise ValueError("Nome muito longo.")
    with SessionLocal() as s:
        existe = s.scalar(select(LeadOpcao).where(and_(
            LeadOpcao.tipo == tipo, func.lower(LeadOpcao.nome) == nome.lower()
        )))
        if existe:
            raise ValueError(f"'{nome}' ja esta cadastrado.")
        prox = (s.scalar(select(func.max(LeadOpcao.ordem)).where(
            LeadOpcao.tipo == tipo)) or 0) + 1
        o = LeadOpcao(tipo=tipo, nome=nome, ordem=prox)
        s.add(o)
        s.commit()
        s.refresh(o)
        return {'id': o.id, 'tipo': o.tipo, 'nome': o.nome, 'ordem': o.ordem}
# ---- Leads HxH: lista de LOCAL propria da tela ------------------------------
LOCAIS_HH_PADRAO = ['BELÉM', 'MANAUS', 'SÃO LUÍS', 'FORTALEZA', 'RONDÔNIA', 'AÇÃO']
def ensure_default_locais_hh():
    """Semeia os locais do Leads HxH. Olha so o tipo 'localhh': a tabela
    lead_opcoes ja vem cheia dos outros tipos, entao checar se ela esta vazia
    nunca semearia nada em banco que ja existe."""
    try:
        with SessionLocal() as s:
            n = s.scalar(select(func.count(LeadOpcao.id)).where(
                LeadOpcao.tipo == 'localhh'))
            if not n:
                for i, nome in enumerate(LOCAIS_HH_PADRAO, start=1):
                    s.add(LeadOpcao(tipo='localhh', nome=nome, ordem=i))
                s.commit()
                print("[init] Locais do Leads HxH criados.")
    except Exception as e:
        print("ERRO AO CRIAR LOCAIS HXH PADRAO:", e)
def delete_lead_opcao(oid):
    """Remove a opcao da lista. Os numeros ja lancados continuam no banco."""
    with SessionLocal() as s:
        s.execute(delete(LeadOpcao).where(LeadOpcao.id == oid))
        s.commit()
# ---- Troca CRM --------------------------------------------------------------
from sqlalchemy.exc import IntegrityError
def _crm_dict(t):
    return {
        'id':                t.id,
        'criado_em':         t.criado_em or '',
        'solicitante':       t.solicitante or '',
        'solicitante_email': t.solicitante_email or '',
        'unidade':           t.unidade or '',
        'deal_id':           t.deal_id or '',
        'deal_url':          t.deal_url or '',
        'lead_nome':         t.lead_nome or '',
        'etapa':             t.etapa or '',
        'funil':             t.funil or '',
        'resp_atual':        t.resp_atual or '',
        'resp_novo':         t.resp_novo or '',
        'resp_novo_id':      t.resp_novo_id or '',
        'status':            t.status or 'pendente',
        'resolvido_por':     t.resolvido_por or '',
        'resolvido_em':      t.resolvido_em or '',
        'erro':              t.erro or '',
    }
def _crm_pendente_igual(s, campos):
    """O pedido pendente que ja existe para esta negociacao e este operador."""
    return s.scalars(
        select(CrmTroca).where(
            CrmTroca.status == 'pendente',
            CrmTroca.deal_id == campos['deal_id'],
            CrmTroca.solicitante_email == campos['solicitante_email'],
            CrmTroca.solicitante == campos['solicitante'],
        ).limit(1)
    ).first()
def create_crm_troca(dados):
    """Grava o pedido que veio da extensao. Devolve (registro, duplicado).

    Duplicado=True quer dizer que o operador ja tinha um pedido PENDENTE para
    a mesma negociacao — devolvemos o que ja esta na fila, e a rota responde
    409. Isso nao e erro: e "seu pedido ja estava la".
    """
    def _t(chave, tam):
        return str(dados.get(chave) or '').strip()[:tam]
    campos = dict(
        solicitante       = _t('solicitante', 200),
        solicitante_email = _t('solicitante_email', 200).lower(),
        unidade           = _t('unidade', 100),
        deal_id           = _t('deal_id', 60),
        deal_url          = _t('deal_url', 400),
        lead_nome         = _t('lead_nome', 300),
        etapa             = _t('etapa', 120),
        funil             = _t('funil', 120),
        resp_atual        = _t('resp_atual', 200),
        resp_novo         = _t('resp_novo', 200),
        resp_novo_id      = _t('resp_novo_id', 60),
        status            = 'pendente',
    )
    with SessionLocal() as s:
        achado = _crm_pendente_igual(s, campos)
        if achado:
            return _crm_dict(achado), True
        t = CrmTroca(**campos)
        s.add(t)
        try:
            s.commit()
        except IntegrityError:
            # Os 2 workers podem gravar no mesmo instante e a consulta acima
            # nao pega isso. O indice unico barra o segundo; aqui a gente
            # devolve o que ficou, em vez de estourar erro na cara do operador.
            s.rollback()
            achado = _crm_pendente_igual(s, campos)
            return (_crm_dict(achado) if achado else None), True
        s.refresh(t)
        return _crm_dict(t), False
def get_crm_trocas(status=None, unidade=None, desde=None, limite=400):
    with SessionLocal() as s:
        q = select(CrmTroca)
        if status:
            q = q.where(CrmTroca.status == status)
        if unidade:
            q = q.where(CrmTroca.unidade == unidade)
        if desde:
            q = q.where(CrmTroca.criado_em >= desde)
        q = q.order_by(CrmTroca.criado_em.desc()).limit(limite)
        itens = [_crm_dict(t) for t in s.scalars(q).all()]
        _anexa_historico(s, itens)
        return itens
def _anexa_historico(s, itens, meses=3):
    """Marca o pedido cuja negociacao JA teve outro pedido na janela.

    So conta o que veio ANTES daquele pedido: a lider precisa saber que a
    negociacao ja passou de mao antes de aprovar mais uma troca. Pedido
    recusado tambem conta — insistir numa troca ja negada e justamente o
    caso que ela tem de ver.
    """
    from datetime import timedelta
    ids = {i['deal_id'] for i in itens if i.get('deal_id')}
    if not ids:
        return
    corte = (datetime.utcnow() - timedelta(days=31 * meses)).isoformat()
    anteriores = s.scalars(
        select(CrmTroca)
        .where(CrmTroca.deal_id.in_(ids))
        .where(CrmTroca.criado_em >= corte)
        .order_by(CrmTroca.criado_em.desc())
    ).all()
    por_deal = {}
    for t in anteriores:
        por_deal.setdefault(t.deal_id or '', []).append(t)
    for i in itens:
        antes = [t for t in por_deal.get(i['deal_id'], [])
                 if t.id != i['id'] and (t.criado_em or '') < (i['criado_em'] or '')]
        i['historico'] = [{'criado_em':  t.criado_em or '',
                           'resp_atual': t.resp_atual or '',
                           'resp_novo':  t.resp_novo or '',
                           'status':     t.status or ''} for t in antes[:4]]
def get_crm_troca(tid):
    with SessionLocal() as s:
        t = s.get(CrmTroca, tid)
        return _crm_dict(t) if t else None
def count_crm_pendentes():
    with SessionLocal() as s:
        n = s.scalar(select(func.count(CrmTroca.id))
                     .where(CrmTroca.status == 'pendente'))
        return int(n or 0)
def get_crm_unidades():
    """Unidades que ja apareceram em algum pedido — alimenta o filtro da tela."""
    with SessionLocal() as s:
        linhas = s.scalars(select(CrmTroca.unidade).distinct()).all()
        return sorted({(u or '').strip() for u in linhas if (u or '').strip()})
def get_crm_trocas_do_solicitante(email, limite=30):
    """Os pedidos daquele operador, para a extensao mostrar o andamento.

    So o essencial. A extensao vive no navegador de quem atende, entao quanto
    menos dado passar por la, melhor: nada de telefone, unidade, link, nem o
    texto do erro, que pode trazer resposta crua do RD.
    """
    email = (email or '').strip().lower()
    if not email:
        return []
    try:
        limite = max(1, min(int(limite or 30), 100))
    except (TypeError, ValueError):
        limite = 30
    with SessionLocal() as s:
        q = (select(CrmTroca)
             .where(CrmTroca.solicitante_email == email)
             .order_by(CrmTroca.criado_em.desc())
             .limit(limite))
        return [{'id':           t.id,
                 'criado_em':    t.criado_em or '',
                 'deal_id':      t.deal_id or '',
                 'lead_nome':    t.lead_nome or '',
                 'resp_atual':   t.resp_atual or '',
                 'status':       t.status or 'pendente',
                 'resolvido_em': t.resolvido_em or ''}
                for t in s.scalars(q).all()]
def resolve_crm_troca(tid, status, quem, erro=''):
    """Marca o pedido como feito / recusado / erro.

    Quem ja esta 'feito' nao muda mais: se duas lideres clicarem na mesma
    linha ao mesmo tempo, a segunda nao refaz a troca no RD nem apaga o
    registro de quem resolveu primeiro.
    """
    with SessionLocal() as s:
        t = s.get(CrmTroca, tid)
        if not t:
            return None
        if t.status == 'feito':
            return _crm_dict(t)
        t.status = status
        t.erro = (erro or '')[:2000]
        if status in ('feito', 'recusado'):
            t.resolvido_por = (quem or '')[:200]
            t.resolvido_em = datetime.utcnow().isoformat()
        s.commit()
        s.refresh(t)
        return _crm_dict(t)
# ---- Token pessoal do RD Station --------------------------------------------
# A cifra usa a TOKEN_KEY do ambiente. Sem ela, nenhum token pode ser gravado
# nem lido — o sistema diz isso na cara em vez de guardar credencial em claro.
# Trocar a TOKEN_KEY nao apaga nada, mas torna o que esta gravado ilegivel:
# cada lider cadastra o token dela de novo. E recuperavel, so da trabalho.
import base64 as _b64
import hashlib as _hash
def _token_fernet():
    """A chave da cifra.

    Usa a TOKEN_KEY se existir; senao, a FLASK_SECRET, que ja esta no
    ambiente em producao. Assim nao e preciso criar variavel nova so para a
    tela do token funcionar.

    Trocar a chave usada nao apaga nada, mas torna o que esta gravado
    ilegivel: cada lider cadastra o token dela de novo.
    """
    frase = (os.environ.get('TOKEN_KEY', '').strip()
             or os.environ.get('FLASK_SECRET', '').strip())
    if not frase:
        return None
    try:
        from cryptography.fernet import Fernet
    except ImportError:
        print("[token] biblioteca 'cryptography' ausente — veja requirements.txt")
        return None
    chave = _b64.urlsafe_b64encode(_hash.sha256(frase.encode('utf-8')).digest())
    return Fernet(chave)
def cifra_ligada():
    return _token_fernet() is not None
def set_crm_token(user_id, token, nome='', email='', org=''):
    """Guarda (ou troca) o token da pessoa. Devolve True se gravou.

    O nome, o e-mail e a empresa vem do proprio RD, da conferencia do token.
    """
    f = _token_fernet()
    if not f:
        return False
    token = (token or '').strip()
    if not token:
        return False
    cif = f.encrypt(token.encode('utf-8')).decode('ascii')
    agora = datetime.utcnow().isoformat()
    with SessionLocal() as s:
        t = s.scalar(select(CrmToken).where(CrmToken.user_id == user_id))
        if not t:
            t = CrmToken(user_id=user_id)
            s.add(t)
        t.token_cif  = cif
        t.criado_em  = agora
        t.ultimo_uso = ''
        t.rd_nome    = (nome  or '')[:200]
        t.rd_email   = (email or '')[:200]
        t.rd_org     = (org   or '')[:200]
        s.commit()
    return True
def get_crm_token(user_id):
    """Devolve o token em claro para usar na chamada ao RD, ou None.

    So quem vai falar com o RD chama isto. Nenhuma rota devolve esse valor
    para a tela.
    """
    f = _token_fernet()
    if not f:
        return None
    with SessionLocal() as s:
        t = s.scalar(select(CrmToken).where(CrmToken.user_id == user_id))
        if not t or not (t.token_cif or ''):
            return None
        try:
            return f.decrypt(t.token_cif.encode('ascii')).decode('utf-8')
        except Exception:
            # TOKEN_KEY trocada: o que esta gravado nao abre mais.
            return None
def marca_uso_crm_token(user_id):
    with SessionLocal() as s:
        s.execute(update(CrmToken).where(CrmToken.user_id == user_id)
                  .values(ultimo_uso=datetime.utcnow().isoformat()))
        s.commit()
def status_crm_token(user_id):
    """O que a tela pode saber: se existe, de quem e, e as datas.
    Nunca o token."""
    vazio = {'configurado': False, 'criado_em': '', 'ultimo_uso': '',
             'rd_nome': '', 'rd_email': '', 'rd_org': ''}
    with SessionLocal() as s:
        t = s.scalar(select(CrmToken).where(CrmToken.user_id == user_id))
        if not t or not (t.token_cif or ''):
            return vazio
        return {'configurado': True,
                'criado_em':  t.criado_em or '',
                'ultimo_uso': t.ultimo_uso or '',
                'rd_nome':    t.rd_nome or '',
                'rd_email':   t.rd_email or '',
                'rd_org':     t.rd_org or ''}
def delete_crm_token(user_id):
    with SessionLocal() as s:
        s.execute(delete(CrmToken).where(CrmToken.user_id == user_id))
        s.commit()
def conta_crm_tokens():
    with SessionLocal() as s:
        return int(s.scalar(select(func.count(CrmToken.id))) or 0)

# ---- Indicacoes (extensao -> lider aprova -> RD) ---------------------------
# A operadora preenche a indicacao na extensao e ela fica parada aqui. So
# quando uma lider aprova e que a negociacao nasce no RD, com o token DELA
# (o mesmo da Troca CRM). Os *_id — operadora, unidade, bairro e quem
# resolveu — sao preenchidos pelo gatilho do banco a partir dos nomes,
# igual a Troca CRM: o Python nao precisa saber os ids.
from sqlalchemy import BigInteger as _BigInt, JSON as _JSON
from sqlalchemy.dialects.postgresql import JSONB as _JSONB
_JSON_PG = _JSON().with_variant(_JSONB(), 'postgresql')

class Indicacao(Base):
    __tablename__ = 'indicacoes'
    id                = Column(Integer, primary_key=True, autoincrement=True)
    criado_em         = Column(String(40), default=lambda: datetime.utcnow().isoformat())
    operadora_id      = Column(_BigInt)
    operadora         = Column(String(200), default='')
    operadora_email   = Column(String(200), default='')
    unidade_id        = Column(Integer)
    unidade           = Column(String(100), default='')   # Unidade de Agendamento
    bairro_id         = Column(Integer)
    bairro            = Column(String(120), default='')
    indicante_deal_id = Column(String(60),  default='')   # negociacao de quem indicou
    indicante_nome    = Column(String(300), default='')
    indicado_nome     = Column(String(300), default='')   # tambem e o nome da negociacao
    indicado_telefone = Column(String(30),  default='')   # so digitos
    indicado_cargo    = Column(String(200), default='')
    indicado_email    = Column(String(200), default='')
    grau_parentesco   = Column(String(60),  default='')
    fonte             = Column(String(120), default='')
    funil             = Column(String(120), default='')
    etapa             = Column(String(120), default='')
    responsavel       = Column(String(200), default='')
    campos            = Column(_JSON_PG)                  # [{rotulo, valor}] para ler
    resumo            = Column(Text, default='')          # conversa copiada
    rd_payload        = Column(_JSON_PG)                  # o que vai para o RD, com ids
    status            = Column(String(20), default='pendente')  # pendente|processando|erro|aprovada|recusada
    resolvido_por_id  = Column(_BigInt)
    resolvido_por     = Column(String(200), default='')
    resolvido_em      = Column(String(40),  default='')
    motivo            = Column(Text, default='')
    rd_deal_id        = Column(String(60),  default='')
    rd_deal_url       = Column(String(400), default='')
    erro              = Column(Text, default='')
    __table_args__ = (
        Index('idx_indicacao_criado', 'criado_em'),
        Index('idx_indicacao_status', 'status'),
        Index('idx_indicacao_unidade', 'unidade_id'),
        Index('idx_indicacao_operadora', 'operadora_id'),
        Index('uq_indicacao_pendente', 'indicado_telefone', unique=True,
              postgresql_where=_sa_text("status = 'pendente'"),
              sqlite_where=_sa_text("status = 'pendente'")),
    )

IND_ABERTAS = ('pendente', 'processando', 'erro')

def _ind_dict(i, completo=False):
    d = {
        'id':                i.id,
        'criado_em':         i.criado_em or '',
        'operadora_id':      i.operadora_id,
        'operadora':         i.operadora or '',
        'unidade_id':        i.unidade_id,
        'unidade':           i.unidade or '',
        'bairro_id':         i.bairro_id,
        'bairro':            i.bairro or '',
        'indicante_deal_id': i.indicante_deal_id or '',
        'indicante_nome':    i.indicante_nome or '',
        'indicado_nome':     i.indicado_nome or '',
        'indicado_telefone': i.indicado_telefone or '',
        'indicado_cargo':    i.indicado_cargo or '',
        'indicado_email':    i.indicado_email or '',
        'grau_parentesco':   i.grau_parentesco or '',
        'fonte':             i.fonte or '',
        'funil':             i.funil or '',
        'etapa':             i.etapa or '',
        'responsavel':       i.responsavel or '',
        'campos':            i.campos if isinstance(i.campos, list) else [],
        'status':            i.status or 'pendente',
        'resolvido_por':     i.resolvido_por or '',
        'resolvido_em':      i.resolvido_em or '',
        'motivo':            i.motivo or '',
        'rd_deal_id':        i.rd_deal_id or '',
        'rd_deal_url':       i.rd_deal_url or '',
        'erro':              i.erro or '',
        'tem_conversa':      bool((i.resumo or '').strip()),
    }
    if completo:
        # A conversa so sai quando a lider abre a indicacao: pode ter dado de
        # saude e nao precisa viajar na lista inteira a cada atualizacao.
        d['resumo'] = i.resumo or ''
        d['rd_payload'] = i.rd_payload if isinstance(i.rd_payload, dict) else {}
    return d

def _ind_aberta_mesmo_tel(s, tel):
    return s.scalars(select(Indicacao).where(
        Indicacao.indicado_telefone == tel,
        Indicacao.status.in_(IND_ABERTAS)).limit(1)).first()

def create_indicacao(campos):
    """Grava a indicacao que veio da extensao. Devolve (registro, duplicado).

    Duplicado=True: o mesmo telefone ja tem indicacao esperando a lider. A
    rota responde 409 e a extensao mostra "ja estava na fila".
    """
    tel = campos.get('indicado_telefone') or ''
    with SessionLocal() as s:
        achado = _ind_aberta_mesmo_tel(s, tel) if tel else None
        if achado:
            return _ind_dict(achado), True
        i = Indicacao(**campos)
        s.add(i)
        try:
            s.commit()
        except IntegrityError:
            # Dois envios no mesmo instante: o indice unico barra o segundo.
            s.rollback()
            achado = _ind_aberta_mesmo_tel(s, tel)
            return (_ind_dict(achado) if achado else None), True
        s.refresh(i)
        return _ind_dict(i), False

def get_indicacoes(desde=None, ate=None, limite=5000):
    """A lista da tela. Sem a conversa (ela vem so ao abrir uma)."""
    with SessionLocal() as s:
        q = select(Indicacao)
        if desde:
            q = q.where(Indicacao.criado_em >= desde)
        if ate:
            q = q.where(Indicacao.criado_em < ate)
        q = q.order_by(Indicacao.criado_em.desc()).limit(limite)
        itens = [_ind_dict(i) for i in s.scalars(q).all()]
        # Nome da unidade e do bairro pelo id, do cadastro — o texto que veio
        # da extensao fica so de reserva.
        try:
            unid = {u.id: u.nome for u in s.scalars(select(Unidade)).all()}
            bai = {b.id: b.nome for b in s.scalars(select(Bairro)).all()}
        except Exception:
            unid, bai = {}, {}
        for d in itens:
            d['unidade_nome'] = unid.get(d['unidade_id']) or d['unidade']
            d['bairro_nome'] = bai.get(d['bairro_id']) or d['bairro']
        return itens

def get_indicacao(iid):
    with SessionLocal() as s:
        i = s.get(Indicacao, iid)
        return _ind_dict(i, completo=True) if i else None

def count_indicacoes_pendentes():
    with SessionLocal() as s:
        n = s.scalar(select(func.count(Indicacao.id))
                     .where(Indicacao.status.in_(IND_ABERTAS)))
        return int(n or 0)

def trava_indicacao(iid, quem):
    """Marca 'processando' antes de falar com o RD. Devolve (registro, motivo).

    E o que impede duas lideres de criarem DUAS negociacoes clicando juntas:
    so uma consegue virar o status. motivo='' quer dizer "pode seguir".
    Se o servidor cair no meio, depois de 3 minutos libera de novo.
    """
    from datetime import timedelta
    agora = datetime.utcnow()
    velho = (agora - timedelta(minutes=3)).isoformat()
    with SessionLocal() as s:
        r = s.execute(
            update(Indicacao)
            .where(Indicacao.id == iid)
            .where(Indicacao.status.in_(('pendente', 'erro'))
                   | ((Indicacao.status == 'processando')
                      & (Indicacao.resolvido_em < velho)))
            .values(status='processando', resolvido_por=(quem or '')[:200],
                    resolvido_em=agora.isoformat()))
        s.commit()
        i = s.get(Indicacao, iid)
        if not i:
            return None, 'nao_achou'
        s.refresh(i)
        if r.rowcount == 1:
            return _ind_dict(i, completo=True), ''
        return _ind_dict(i, completo=True), (i.status or '')

def resolve_indicacao(iid, status, quem, motivo='', erro='',
                      rd_deal_id='', rd_deal_url=''):
    """Fecha a indicacao: aprovada / recusada / erro.

    Aprovada nao muda mais. Recusar so vale para a que ainda esta aberta e
    ninguem esta aprovando agora.
    """
    with SessionLocal() as s:
        i = s.get(Indicacao, iid)
        if not i:
            return None
        if i.status in ('aprovada', 'recusada'):
            return _ind_dict(i)
        if status == 'recusada' and i.status == 'processando':
            return _ind_dict(i)
        i.status = status
        i.resolvido_por = (quem or '')[:200]
        i.resolvido_em = datetime.utcnow().isoformat()
        i.erro = (erro or '')[:2000]
        if status == 'recusada':
            i.motivo = (motivo or '')[:1000]
        if rd_deal_id:
            i.rd_deal_id = str(rd_deal_id)[:60]
            i.rd_deal_url = (rd_deal_url or '')[:400]
        s.commit()
        s.refresh(i)
        return _ind_dict(i)

def get_indicacoes_da_operadora(email, limite=30):
    """Para a extensao mostrar o andamento. So o essencial: sem telefone,
    sem conversa, sem o texto cru do erro do RD."""
    email = (email or '').strip().lower()
    if not email:
        return []
    try:
        limite = max(1, min(int(limite or 30), 100))
    except (TypeError, ValueError):
        limite = 30
    with SessionLocal() as s:
        q = (select(Indicacao)
             .where(Indicacao.operadora_email == email)
             .order_by(Indicacao.criado_em.desc())
             .limit(limite))
        out = []
        for i in s.scalars(q).all():
            st = i.status or 'pendente'
            out.append({
                'id':            i.id,
                'criado_em':     i.criado_em or '',
                'indicado_nome': i.indicado_nome or '',
                # processando e erro, para a operadora, ainda e "aguardando"
                'status':        st if st in ('aprovada', 'recusada') else 'pendente',
                'motivo':        (i.motivo or '') if st == 'recusada' else '',
                'rd_deal_id':    i.rd_deal_id or '',
                'resolvido_em':  (i.resolvido_em or '') if st in ('aprovada', 'recusada') else '',
            })
        return out
# ---- Punicoes (pedido -> aprovacao -> Comparecimento) ---------------------
# A lider lanca a punicao na aba Punicoes; outra (ou ela mesma) aprova. So a
# APROVADA vai para a coluna PUNICOES do Comparecimento da unidade, no dia da
# linha e no nome do TMK — e dali segue o caminho de sempre (rank geral,
# Acompanhamento TMK, Power BI).
#
# O que foi somado fica anotado no proprio pedido (aplicado_*). Desfazer ou
# recusar depois de aprovada tira EXATAMENTE aquilo, do mesmo lugar, mesmo que
# alguem tenha mexido no numero na mao no Comparecimento depois.
class PunicaoMotivo(Base):
    __tablename__ = 'punicoes_motivos'
    id    = Column(Integer, primary_key=True, autoincrement=True)
    nome  = Column(String(80), nullable=False)
    cor   = Column(String(16), default='#a78bfa')
    ordem = Column(Integer, default=0)


class PunicaoPedido(Base):
    __tablename__ = 'punicoes_pedidos'
    id         = Column(Integer, primary_key=True, autoincrement=True)
    data       = Column(String(10), nullable=False)      # YYYY-MM-DD, vai para o Comparecimento
    lider      = Column(String(200), default='')
    tmk        = Column(String(200), default='')
    unidade    = Column(String(100), default='')
    motivo_id  = Column(Integer, default=0)
    qtd        = Column(Integer, default=1)              # comparecimentos que perde
    obs        = Column(Text, default='')
    status     = Column(String(12), default='pendente')  # pendente | aprovada | recusada
    decidido_por = Column(String(200), default='')
    decidido_em  = Column(String(40), default='')
    # o que foi somado no Comparecimento ao aprovar (para desfazer certo)
    aplicado_unidade = Column(String(100), default='')
    aplicado_data    = Column(String(10), default='')
    aplicado_nome    = Column(String(200), default='')
    aplicado_qtd     = Column(Integer, default=0)
    # para quando a linha vier da Confirmacao (proxima etapa)
    atendente  = Column(String(100), default='')
    contato    = Column(String(100), default='')
    conf_id    = Column(Integer, nullable=True)
    criado_por = Column(String(200), default='')
    criado_em  = Column(String(40), default='')
    updated_at = Column(String(40), default='')
    # preenchidos pelo gatilho do banco (tg_ids_punicoes_pedidos), igual Faltas
    colaborador_id = Column(Integer, nullable=True)
    lider_id       = Column(Integer, nullable=True)
    __table_args__ = (
        Index('idx_punped_data', 'data'),
        Index('idx_punped_status', 'status'),
    )


PUN_STATUS = ('pendente', 'aprovada', 'recusada')


def _pun_motivo_dict(m):
    return {'id': m.id, 'nome': m.nome, 'cor': m.cor or '#a78bfa',
            'ordem': m.ordem or 0}


def get_punicoes_motivos():
    with SessionLocal() as s:
        rows = s.scalars(select(PunicaoMotivo)
                         .order_by(PunicaoMotivo.ordem, PunicaoMotivo.id)).all()
        return [_pun_motivo_dict(r) for r in rows]


def create_punicao_motivo(nome, cor=''):
    nome = ' '.join(str(nome or '').split()).upper()
    if not nome:
        raise ValueError("Digite o nome da flag.")
    if len(nome) > 80:
        raise ValueError("Nome muito longo.")
    cor = str(cor or '').strip()
    if not re.match(r'^#[0-9A-Fa-f]{6}$', cor):
        cor = '#a78bfa'
    with SessionLocal() as s:
        if s.scalar(select(PunicaoMotivo).where(
                func.upper(PunicaoMotivo.nome) == nome)):
            raise ValueError("Ja existe uma flag com esse nome.")
        prox = (s.scalar(select(func.max(PunicaoMotivo.ordem))) or 0) + 1
        m = PunicaoMotivo(nome=nome, cor=cor, ordem=prox)
        s.add(m)
        s.commit()
        s.refresh(m)
        return _pun_motivo_dict(m)


def _pun_dict(p):
    return {'id': p.id, 'data': p.data, 'lider': p.lider or '', 'tmk': p.tmk or '',
            'unidade': p.unidade or '', 'motivo_id': p.motivo_id or 0,
            'qtd': p.qtd or 0, 'obs': p.obs or '',
            'status': p.status or 'pendente',
            'decidido_por': p.decidido_por or '', 'decidido_em': p.decidido_em or '',
            'aplicado_qtd': p.aplicado_qtd or 0,
            'atendente': p.atendente or '', 'contato': p.contato or '',
            'criado_por': p.criado_por or ''}


def get_punicoes_pedidos(ano=None, mes=None, dia=None):
    if not ano:
        ini, fim = '0000-01-01', '9999-12-31'
    elif not mes:
        ini, fim = '%04d-01-01' % ano, '%04d-12-31' % ano
    elif dia:
        ini = fim = '%04d-%02d-%02d' % (ano, mes, dia)
    else:
        ini, fim = '%04d-%02d-01' % (ano, mes), '%04d-%02d-31' % (ano, mes)
    with SessionLocal() as s:
        rows = s.scalars(
            select(PunicaoPedido)
            .where(and_(PunicaoPedido.data >= ini, PunicaoPedido.data <= fim))
            .order_by(PunicaoPedido.data, PunicaoPedido.id)).all()
                # veio da Confirmacao: o nome do TMK como estava na planilha, so para
        # conferencia na tela (o que vale e o TMK do cadastro)
        cids = [r.conf_id for r in rows if r.conf_id]
        plan = {}
        if cids:
            for cid, tmk, cli in s.execute(
                    select(Confirmacao.id, Confirmacao.tmk, Confirmacao.cliente)
                    .where(Confirmacao.id.in_(cids))).all():
                plan[cid] = ((tmk or '').strip(), (cli or '').strip())
          # a pessoa esta no Hora a Hora daquela unidade naquele dia? (uma
        # leitura por unidade/dia, nao uma por linha)
        conn, dia = s.connection(), {}
        out = []
        for r in rows:
            d = _pun_dict(r)
            tmk, cli = plan.get(r.conf_id) or ('', '')
            d['tmk_planilha'] = tmk
            d['cliente'] = cli
            if r.status != 'aprovada' and (r.tmk or '').strip() and (r.unidade or '').strip():
                k = (r.unidade, r.data)
                if k not in dia:
                    dia[k] = _pun_nomes_do_dia(conn, r.unidade, r.data)
                d['no_dia'] = _nome_chave(r.tmk) in dia[k]
            else:
                d['no_dia'] = True
            out.append(d)
        return out


def count_punicoes_pendentes():
    with SessionLocal() as s:
        return int(s.scalar(select(func.count(PunicaoPedido.id)).where(
            PunicaoPedido.status == 'pendente')) or 0)


def upsert_punicao_pedido(dados, quem=''):
    """Cria (sem id) ou atualiza (com id). Linha APROVADA nao muda data, TMK,
    unidade nem numero — senao o desconto no Comparecimento ficaria errado.
    Lider, motivo e observacao continuam editaveis."""
    now = datetime.utcnow().isoformat()
    try:
        pid = int(dados.get('id') or 0)
    except (TypeError, ValueError):
        pid = 0                      # id provisorio da tela ('n1'...) = novo
    data = str(dados.get('data') or '').strip()
    if not re.match(r'^\d{4}-\d{2}-\d{2}$', data):
        raise ValueError("Data invalida. Use YYYY-MM-DD.")
    tmk     = ' '.join(str(dados.get('tmk') or '').split())[:200]
    lider   = ' '.join(str(dados.get('lider') or '').split()).upper()[:200]
    unidade = str(dados.get('unidade') or '').strip()[:100]
    obs     = str(dados.get('obs') or '')[:500]
    try:
        motivo_id = int(dados.get('motivo_id') or 0)
    except (TypeError, ValueError):
        motivo_id = 0
    try:
        qtd = int(float(dados.get('qtd') or 0))
    except (TypeError, ValueError):
        qtd = 0
    if qtd < 0 or qtd > 99:
        raise ValueError("A punicao vai de 0 a 99 comparecimentos.")

    with SessionLocal() as s:
        p = s.scalar(select(PunicaoPedido).where(PunicaoPedido.id == pid)) if pid else None
        if p is None:
            p = PunicaoPedido(data=data, status='pendente', criado_por=(quem or '')[:200],
                              criado_em=now)
            s.add(p)
        elif p.status == 'aprovada' and (
                p.data != data or (p.tmk or '') != tmk or
                (p.unidade or '') != unidade or (p.qtd or 0) != qtd):
            raise ValueError("Punicao aprovada: desfaca a aprovacao para mudar "
                             "data, TMK, unidade ou numero.")
        p.data = data
        p.tmk = tmk
        p.lider = lider
        p.unidade = unidade
        p.motivo_id = motivo_id
        p.qtd = qtd
        p.obs = obs
        p.updated_at = now
        s.commit()
        s.refresh(p)
        out = _pun_dict(p)
        # a tela usa isto para pintar (ou tirar) o vermelho na hora
        out['no_dia'] = (not tmk or not unidade or
                         _pun_no_dia(s.connection(), tmk, unidade, data))
        return out


def delete_punicao_pedido(pid):
    with SessionLocal() as s:
        p = s.scalar(select(PunicaoPedido).where(PunicaoPedido.id == pid))
        if not p:
            return
        if p.status == 'aprovada':
            raise ValueError("Punicao aprovada: desfaca a aprovacao antes de excluir.")
        s.delete(p)
        s.commit()


def _pun_soma(cd, nome, delta):
    """Soma 'delta' em cd['__punicoes__'][nome] (nunca abaixo de 0). O nome e
    procurado do mesmo jeito que o resto do sistema compara (_nome_chave).
    Devolve (chave_usada, quanto_mudou_de_verdade)."""
    pun = cd.get('__punicoes__')
    if not isinstance(pun, dict):
        pun = {}
        cd['__punicoes__'] = pun
    chave = None
    for k in pun:
        if _nome_chave(k) == _nome_chave(nome):
            chave = k
            break
    if chave is None:
        chave = nome
    try:
        atual = int(float(pun.get(chave) or 0))
    except (TypeError, ValueError):
        atual = 0
    novo = max(0, atual + int(delta))
    pun[chave] = novo
    return chave, novo - atual


def _pun_mexe_comparecimento(conn, unit, date, nome, delta):
    """Muda a coluna PUNICOES do Comparecimento de um dia. Roda DENTRO da
    transacao de quem chamou: se o resto falhar, isto tambem volta."""
    if _eh_postgres():
        # a mesma trava do gravar_comparecimento: ninguem grava o dia no meio
        conn.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"),
                     {'k': 'dia|' + unit + '|' + date})
        r = conn.execute(text(
            "SELECT comparecimento_data FROM appt_periodo(NULL, NULL, :u, :d) LIMIT 1"),
            {'u': unit, 'd': date}).first()
        cd = r[0] if r else {}
        if isinstance(cd, str):
            cd = _safe_json_loads(cd, {})
        if not isinstance(cd, dict):
            cd = {}
        chave, mudou = _pun_soma(cd, nome, delta)
        conn.execute(text("SELECT gravar_comparecimento(:u, :d, :c)"),
                     {'u': unit, 'd': date, 'c': json.dumps(cd, ensure_ascii=False)})
        return chave, mudou
    a = conn.execute(select(Appointment.id, Appointment.comparecimento_data).where(
        and_(Appointment.unit == unit, Appointment.date == date))).first()
    cd = _safe_json_loads(a[1], {}) if a else {}
    if not isinstance(cd, dict):
        cd = {}
    chave, mudou = _pun_soma(cd, nome, delta)
    payload = json.dumps(cd, ensure_ascii=False)
    if a:
        conn.execute(update(Appointment).where(Appointment.id == a[0])
                     .values(comparecimento_data=payload))
    else:
        conn.execute(insert(Appointment).values(unit=unit, date=date, leader='',
                                                rows='[]', comparecimento_data=payload))
    return chave, mudou
def _pun_nomes_do_dia(conn, unidade, data):
    """Quem esta no Hora a Hora daquela unidade naquele dia (nomes ja em
    _nome_chave). Sao essas as linhas do Comparecimento do dia: quem nao esta
    aqui nao tem onde a punicao aparecer."""
    unidade = (unidade or '').strip()
    data = (data or '').strip()
    if not unidade or not data:
        return set()
    if _eh_postgres():
        r = conn.execute(text(
            "SELECT rows FROM appt_periodo(NULL, NULL, :u, :d) LIMIT 1"),
            {'u': unidade, 'd': data}).first()
    else:
        r = conn.execute(select(Appointment.rows).where(and_(
            Appointment.unit == unidade, Appointment.date == data))).first()
    linhas = r[0] if r else []
    if isinstance(linhas, str):
        linhas = _safe_json_loads(linhas, [])
    return {_nome_chave(x.get('name')) for x in (linhas if isinstance(linhas, list) else [])
            if isinstance(x, dict) and (x.get('name') or '').strip()}


def _pun_no_dia(conn, tmk, unidade, data):
    """A pessoa esta no Hora a Hora daquela unidade naquele dia?"""
    return bool(_nome_chave(tmk)) and _nome_chave(tmk) in _pun_nomes_do_dia(conn, unidade, data)

def decide_punicao(pid, status, quem):
    """Aprova, recusa ou volta para pendente.

    pendente/recusada -> aprovada : soma no Comparecimento e anota o que somou
    aprovada -> pendente/recusada : tira exatamente o que foi somado
    O pedido e o Comparecimento mudam na MESMA transacao: ou os dois, ou nada.
    """
    if status not in PUN_STATUS:
        raise ValueError("Status invalido.")
    now = datetime.utcnow().isoformat()
    with engine.begin() as conn:
        q = select(PunicaoPedido.__table__).where(PunicaoPedido.id == pid)
        if _eh_postgres():
            q = q.with_for_update()          # duas lideres no mesmo clique
        p = conn.execute(q).mappings().first()
        if not p:
            raise ValueError("Punicao nao encontrada.")
        atual = p['status'] or 'pendente'
        if atual == status:
            return _pun_dict_map(p)
        vals = {'status': status, 'updated_at': now}

        if status == 'aprovada':
            if not (p['tmk'] or '').strip():
                raise ValueError("Escolha o TMK antes de aprovar.")
            if not (p['unidade'] or '').strip():
                raise ValueError("Escolha a unidade antes de aprovar.")
            if not (p['lider'] or '').strip():
                raise ValueError("Escolha a lider antes de aprovar.")
            if not p['motivo_id']:
                raise ValueError("Escolha o motivo antes de aprovar.")
            if int(p['qtd'] or 0) <= 0:
                raise ValueError("Digite quantos comparecimentos ela perde.")
            if not _pun_no_dia(conn, p['tmk'], p['unidade'], p['data']):
                raise ValueError(
                    '"%s" nao esta no Hora a Hora de %s em %s/%s. Confira a pessoa, '
                    'a unidade ou a data antes de aprovar - senao a punicao nao '
                    'aparece no Comparecimento dela.'
                    % (p['tmk'], p['unidade'], p['data'][8:10], p['data'][5:7]))
            chave, mudou = _pun_mexe_comparecimento(
                conn, p['unidade'], p['data'], p['tmk'], int(p['qtd']))
            vals.update(aplicado_unidade=p['unidade'], aplicado_data=p['data'],
                        aplicado_nome=chave, aplicado_qtd=mudou)
        elif atual == 'aprovada':
            if int(p['aplicado_qtd'] or 0) > 0:
                _pun_mexe_comparecimento(
                    conn, p['aplicado_unidade'] or p['unidade'],
                    p['aplicado_data'] or p['data'],
                    p['aplicado_nome'] or p['tmk'], -int(p['aplicado_qtd']))
            vals.update(aplicado_unidade='', aplicado_data='', aplicado_nome='',
                        aplicado_qtd=0)

        if status == 'pendente':
            vals.update(decidido_por='', decidido_em='')
        else:
            vals.update(decidido_por=(quem or '')[:200], decidido_em=now)
        conn.execute(update(PunicaoPedido.__table__)
                     .where(PunicaoPedido.id == pid).values(**vals))
        novo = conn.execute(select(PunicaoPedido.__table__)
                            .where(PunicaoPedido.id == pid)).mappings().first()
        return _pun_dict_map(novo)


def _pun_dict_map(m):
    return {'id': m['id'], 'data': m['data'], 'lider': m['lider'] or '',
            'tmk': m['tmk'] or '', 'unidade': m['unidade'] or '',
            'motivo_id': m['motivo_id'] or 0, 'qtd': m['qtd'] or 0,
            'obs': m['obs'] or '', 'status': m['status'] or 'pendente',
            'decidido_por': m['decidido_por'] or '',
            'decidido_em': m['decidido_em'] or '',
            'aplicado_qtd': m['aplicado_qtd'] or 0,
            'atendente': m['atendente'] or '', 'contato': m['contato'] or '',
            'criado_por': m['criado_por'] or ''}

# ---- Punicoes vindas da Confirmacao ----------------------------------------
# Quem cuida das punicoes clica no "+" de uma linha da Confirmacao: a linha
# vira um pedido AGUARDANDO na aba Punicoes, com atendente, TMK, unidade,
# contato e o comentario dela. Uma linha da Confirmacao vira no maximo UM
# pedido (conf_id) — clicar de novo mostra o que ja foi enviado.
def get_confirmacao(cid):
    with SessionLocal() as s:
        c = s.get(Confirmacao, cid)
        return _conf_to_dict(c) if c else None


def punicoes_por_conf(ids):
    """{conf_id: {'id','status','criado_em','obs','qtd'}} das linhas ja enviadas."""
    ids = [int(x) for x in ids if str(x).isdigit()][:3000]
    if not ids:
        return {}
    with SessionLocal() as s:
        rows = s.scalars(select(PunicaoPedido)
                         .where(PunicaoPedido.conf_id.in_(ids))).all()
        return {r.conf_id: {'id': r.id, 'status': r.status or 'pendente',
                            'criado_em': r.criado_em or '', 'obs': r.obs or '',
                            'qtd': r.qtd or 0, 'data': r.data,
                            'tmk': r.tmk or '', 'unidade': r.unidade or ''}
                for r in rows}


def cria_punicao_da_conf(conf_id, data, campos, quem=''):
    """Cria o pedido a partir da linha da Confirmacao. Devolve (pedido, ja_existia).

    'campos' vem pronto do app.py (tmk, unidade e lider ja resolvidos contra o
    cadastro). A data e a do dia em que a pessoa enviou — e ela que vai para o
    Comparecimento quando a punicao for aprovada.
    """
    if not re.match(r'^\d{4}-\d{2}-\d{2}$', str(data or '')):
        raise ValueError("Data invalida.")
    now = datetime.utcnow().isoformat()
    with SessionLocal() as s:
        ja = s.scalar(select(PunicaoPedido).where(PunicaoPedido.conf_id == conf_id))
        if ja:
            return _pun_dict(ja), True
        p = PunicaoPedido(
            data=data, status='pendente', qtd=1, motivo_id=0,
            tmk=str(campos.get('tmk') or '')[:200],
            lider=str(campos.get('lider') or '').upper()[:200],
            unidade=str(campos.get('unidade') or '')[:100],
            atendente=str(campos.get('atendente') or '')[:100],
            contato=str(campos.get('contato') or '')[:100],
            obs=str(campos.get('obs') or '')[:500],
            conf_id=conf_id, criado_por=(quem or '')[:200], criado_em=now, updated_at=now)
        s.add(p)
        try:
            s.commit()
        except IntegrityError:
            # dois cliques no mesmo instante: o indice unico do banco barra o
            # segundo, e devolvemos o que ficou gravado
            s.rollback()
            ja = s.scalar(select(PunicaoPedido).where(PunicaoPedido.conf_id == conf_id))
            if ja:
                return _pun_dict(ja), True
            raise
        s.refresh(p)
        return _pun_dict(p), False
# ---- Historico (log de alteracoes) ------------------------------------------
# A tabela 'historico' so recebe INSERT: o proprio banco recusa UPDATE, DELETE
# e TRUNCATE nela. Em SQLite (dev) nao existe, e estas funcoes nao fazem nada.
def registra_historico(itens):
    """Grava uma leva de alteracoes. Nunca levanta erro."""
    if not itens or not _eh_postgres():
        return
    try:
        with engine.begin() as c:
            c.execute(_sa_text(
                "INSERT INTO historico (usuario, aba, data_ref, linha, campo, de, para, rota, "
                "lote, acao, resumo_de, resumo_para) VALUES (:usuario, :aba, :data_ref, "
                ":linha, :campo, :de, :para, :rota, :lote, :acao, :resumo_de, :resumo_para)"),
                itens)
    except Exception as e:
        print('[historico] nao gravou:', e, flush=True)


def get_historico(ini=None, fim=None, aba=None, usuario=None, lancado=None,
                  busca=None, limite=200):
    """Os ultimos salvamentos (lotes) que batem com os filtros, cada um com
    TODAS as suas alteracoes. ini/fim filtram QUANDO foi feito (horario de
    Brasilia); 'lancado' e o comeco do dia lancado ('2026', '2026-12' ou
    '2026-12-08'). 'limite' conta salvamentos."""
    if not _eh_postgres():
        return []
    cond, p = [], {'lim': int(limite or 200)}
    if ini:
        cond.append("(quando AT TIME ZONE 'America/Sao_Paulo')::date >= CAST(:ini AS date)")
        p['ini'] = ini
    if fim:
        cond.append("(quando AT TIME ZONE 'America/Sao_Paulo')::date <= CAST(:fim AS date)")
        p['fim'] = fim
    if aba:
        cond.append("aba LIKE :aba")
        p['aba'] = aba + '%'
    if usuario:
        cond.append("usuario = :usuario")
        p['usuario'] = usuario
    if lancado:
        cond.append("data_ref LIKE :lanc")
        p['lanc'] = lancado + '%'
    if busca:
        cond.append("(linha ILIKE :b OR campo ILIKE :b OR de ILIKE :b OR para ILIKE :b)")
        p['b'] = '%' + busca + '%'
    sql = ("WITH l AS (SELECT lote, max(id) AS ult FROM historico"
           + (" WHERE " + " AND ".join(cond) if cond else "")
           + " GROUP BY lote ORDER BY ult DESC LIMIT :lim) "
           "SELECT h.id, to_char(h.quando AT TIME ZONE 'America/Sao_Paulo', "
           "'DD/MM/YYYY HH24:MI:SS') AS quando, h.usuario, h.aba, h.data_ref, "
           "h.linha, h.campo, h.de, h.para, h.lote, h.acao, h.resumo_de, "
           "h.resumo_para FROM historico h JOIN l ON l.lote = h.lote "
           "ORDER BY l.ult DESC, h.id ASC")
    try:
        with engine.connect() as c:
            return [dict(r._mapping) for r in c.execute(_sa_text(sql), p)]
    except Exception as e:
        print('[historico] nao leu:', e, flush=True)
        return []


def get_historico_opcoes():
    """Usuarios e abas que ja aparecem no historico, para os filtros."""
    if not _eh_postgres():
        return {'usuarios': [], 'abas': []}
    try:
        with engine.connect() as c:
            us = [r[0] for r in c.execute(_sa_text(
                "SELECT DISTINCT usuario FROM historico ORDER BY 1"))]
            ab = [r[0] for r in c.execute(_sa_text(
                "SELECT DISTINCT regexp_replace(split_part(aba, ' · ', 1), "
                "' \\(via .*\\)$', '') FROM historico ORDER BY 1"))]
        return {'usuarios': us, 'abas': ab}
    except Exception:
        return {'usuarios': [], 'abas': []}


def get_historico_marcas(ano, base='alteracao'):
    """Quais meses e dias do ano tem registro, para pintar os seletores de
    dourado. base 'alteracao' = dia em que salvaram; 'lancado' = dia mexido.
    Devolve {'meses': [12, ...], 'dias': {'12': [7, 8, 9], ...}}."""
    vazio = {'meses': [], 'dias': {}}
    if not _eh_postgres():
        return vazio
    if base == 'lancado':
        sql = ("SELECT DISTINCT substr(data_ref, 6, 2) AS m, substr(data_ref, 9, 2) AS d "
               "FROM historico WHERE data_ref LIKE :a")
        p = {'a': '%04d-%%' % int(ano)}
    else:
        sql = ("SELECT DISTINCT to_char(quando AT TIME ZONE 'America/Sao_Paulo', 'MM') AS m, "
               "to_char(quando AT TIME ZONE 'America/Sao_Paulo', 'DD') AS d FROM historico "
               "WHERE (quando AT TIME ZONE 'America/Sao_Paulo') >= make_date(:a, 1, 1) "
               "AND (quando AT TIME ZONE 'America/Sao_Paulo') < make_date(:a + 1, 1, 1)")
        p = {'a': int(ano)}
    try:
        meses, dias = set(), {}
        with engine.connect() as c:
            for m, d in c.execute(_sa_text(sql), p):
                if not (m or '').isdigit():
                    continue
                meses.add(int(m))
                if (d or '').isdigit():
                    dias.setdefault(str(int(m)), set()).add(int(d))
        return {'meses': sorted(meses),
                'dias': {k: sorted(v) for k, v in dias.items()}}
    except Exception as e:
        print('[historico] marcas:', e, flush=True)
        return vazio
