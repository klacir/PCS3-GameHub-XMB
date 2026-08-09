# PCS3 — Game Hub XMB

**Interface estilo PlayStation 3 (Cross Media Bar / XMB) para PC.**

Um hub visual para lançar jogos, ver fotos e vídeos, integrar Steam/Epic e gerir a biblioteca com o visual clássico do XMB do PS3 — ondas de fundo, navegação por colunas, sons de navegação e suporte a comando.

![Python](https://img.shields.io/badge/Python-3.10%2B-blue)
![Flet](https://img.shields.io/badge/UI-Flet-purple)
![Platform](https://img.shields.io/badge/Platform-Windows-lightgrey)
![License](https://img.shields.io/badge/License-Uso%20pessoal-green)

---

## O que é

O **PCS3** recria a experiência da barra multimédia do PlayStation 3 no PC:

- Categorias em **colunas horizontais** (Jogos, Fotos, Vídeo, Configurações, etc.)
- Itens em **lista vertical** por categoria
- Fundo com **ondas WebGL** estilo PS3 (tema dia/noite / por mês)
- Navegação com **teclado** ou **comando** (DualShock / Xbox / genérico)
- Som de navegação, intro de boot e atalhos estilo consola

Ideal para quem quer um frontend unificado e “console-like” para PC, emuladores e lojas digitais.

---

## Funcionalidades

### Biblioteca e jogos
- Adicionar jogos manuais (exe, atalhos, pastas)
- Importação **Steam** e **Epic Games Store**
- Capas (covers) — suporte a SteamGridDB (API key opcional)
- Edição do jogo focado: nome, executável, capa
- Apagar jogo com confirmação
- Histórico de jogos jogados
- Scanner de emuladores / pastas

### Multimédia
- **Fotos** — pastas, visualizador fullscreen, navegação L/R
- **Vídeos** — listagem e reprodução
- Música (pasta dedicada)

### Interface XMB
- Layout clássico PS3 (foco no 1.º quarto do ecrã)
- Subpastas (drill-in) com animação
- Tema de ondas configurável (auto / mês / noite)
- Intro de arranque estilo PS3 (desativável)
- Ícones PS3 opcionais
- Tela cheia: **F11** ou **Alt+Enter**
- Barra de título da janela oculta (visual limpo)
- Sem janela de CMD no `.exe` compilado (`--noconsole` / `--windowed`)

### Controlo
| Ação | Teclado / comando |
|------|-------------------|
| Confirmar / entrar | Enter / Espaço / × |
| Voltar | Escape / ○ |
| Editar jogo focado | □ (Square) / tecla de editar |
| Pedir apagar jogo focado | △ (Triangle) / tecla de apagar |
| Forçar fechar jogo e voltar ao hub | **F12** ou **Ctrl+Shift+K** |
| Matar jogo e regressar ao XMB | **L1 + R1 + Select/Share** (manter ~1 s) |
| Tela cheia | **F11** ou **Alt+Enter** |
| Navegação | Setas / stick / D-pad |

### Sistema
- Definições persistentes (`settings.json` local)
- Idiomas (PT por omissão, EN e outros)
- Volume de navegação e som de boot
- Backup / restauro
- Compilação para `.exe` com PyInstaller (pasta `dist\PCS3\`)

---

## Requisitos

- **Windows 10/11** (recomendado)
- **Python 3.10+** (só para desenvolvimento / compilação)
- Dependências: ver `requirements.txt` (Flet, Pillow, pygame, etc.)

---

## Como executar (desenvolvimento)

```bat
python -m pip install -r requirements.txt
python main.py
```

---

## Como compilar o .exe

1. Abra a pasta do projeto no Prompt de Comando / PowerShell.
2. Execute:

```bat
build_exe.bat
```

ou:

```bat
pack_pyinstaller.bat
```

3. O resultado fica em **`dist\PCS3\`**.
4. Distribua a **pasta inteira** `dist\PCS3\` (não só o `.exe` isolado — precisa de `assets/`).

> **Nota:** use `build_exe_debug.bat` se precisar de consola para ver erros.

Instruções detalhadas: ficheiro **`COMPILAR_EXE.txt`**.

O pacote completo com assets (sons, ícones, branding) está disponível no release / ficheiro ZIP do projeto.

---

## Estrutura do projeto

```
game_hub_xmb/
├── main.py                 # Aplicação principal (Flet + XMB)
├── app/                    # Módulos (áudio, jogos, temas, scanner…)
├── assets/
│   ├── branding/           # Ícone e logo do app
│   ├── fonts/
│   ├── icons/              # Ícones de categorias e PS3
│   ├── sounds/             # Navegação, boot, feedback
│   ├── themes/
│   └── xmb_wave/           # Fundo WebGL (ondas)
├── games/ photos/ videos/ music/ backups/   # Dados do utilizador
├── build_exe.bat           # Build release (sem CMD)
├── build_exe_debug.bat     # Build com consola
├── pack_pyinstaller.bat
├── PCS3.spec
├── requirements.txt
└── COMPILAR_EXE.txt
```

Pastas `games/`, `photos/`, etc. são criadas/usadas em runtime e **não** devem ir com dados pessoais na distribuição limpa.

---

## Configuração rápida

| Definição | Onde |
|-----------|------|
| Idioma | Configurações → Idioma |
| Tela cheia | Configurações ou F11 / Alt+Enter |
| Som de navegação | Configurações (volume 0–100) |
| Tema das ondas | Configurações → tema / auto |
| Chave SteamGridDB | Configurações (capas online) |
| Nome de utilizador | Perfil no hub (padrão: Player 1) |

Ficheiro local: `settings.json` (ao lado do exe ou na raiz em modo dev).

---

## Notas importantes

- Esta distribuição de código **não inclui** a biblioteca de jogos do utilizador, cache de conquistas nem `settings.json` pessoal.
- O `.exe` deve ser corrido a partir da pasta `dist\PCS3\` completa.
- Em desenvolvimento (`python main.py`) a consola do Python aparece — isso é normal. No `.exe` compilado com `--noconsole` a janela preta não deve abrir.
- Projeto orientado a uso pessoal / fan recreation do visual XMB; não afiliado à Sony.

---

## Créditos e inspiração

- Visual e fluxo inspirados no **XMB do PlayStation 3**
- UI: [Flet](https://flet.dev)
- Ondas de fundo: assets WebGL em `assets/xmb_wave/`

---

## Licença / uso

Uso pessoal e educacional. Respeite as marcas e direitos de terceiros (Sony, Steam, Epic, capas de jogos, etc.).

---

**PCS3** — Game Hub XMB para PC.
