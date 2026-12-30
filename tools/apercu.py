#!/usr/bin/env python3
"""Captures d'écran de index.html (encyclopédie : accueil, courses, épreuves, éditions, équipes, coureurs, classements, recherche).

Sert un dossier en local (http.server, port libre, dans un thread) puis pilote Chromium avec Playwright (Node via NODE_PATH).
Chaque page est capturée à 390 px (mobile, suffixe -m) et 1024 px (suffixe -d), thème sombre (seul thème) ; des contrôles (couleurs et contraste des jetons, menu du socle commun et son
repli, groupes repliables, onglets, zones tactiles) complètent le jeu (hors --reel) ; le script journalise les erreurs console,
détecte tout débordement horizontal, vérifie la navigation arrière, l'ancienne URL ?archive= et les zones tactiles de la barre du bas.

    python tools/apercu.py <dossier_de_sortie> [--data tools/fixtures/data]            # jeu fictif (par défaut)
    python tools/apercu.py <dossier_de_sortie> --reel <dossier_servi> [--archives archives]   # données réelles (captures vrai-*)

`--reel` : le dossier servi contient index.html, `data` et `archives` (liens vers les vraies données, lecture seule) ;
le paramètre ?archives= est transmis à la page. Le dossier de sortie est obligatoire (créé s'il n'existe pas).
"""
import argparse
import functools
import http.server
import json
import os
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

RACINE = Path(__file__).resolve().parent.parent
NODE_PATH = "/opt/node-tools/node_modules"

# Script Node (Playwright). Reçoit sa configuration en JSON dans APERCU_CONF.
# page au premier plan : la feuille du dessus, sinon <main>
PREMIER = ":is(.cm-fond:last-of-type .fe-page, body:not(.fe-ouverte) #main)"
# identité d'une fiche : dans l'en-tête de la feuille du dessus (plus de bandeau répété dessous)
TETE = ".cm-fond:last-of-type .cm-feuille-tete"

SCRIPT_NODE = r"""
const { chromium } = require('playwright');
const fs = require('fs'), path = require('path');
const conf = JSON.parse(process.env.APERCU_CONF);
const FLAG_SVG = '<svg xmlns="http://www.w3.org/2000/svg" width="40" height="28"><rect width="40" height="28" fill="#94a3b8"/><rect y="9" width="40" height="10" fill="#e2e8f0"/></svg>';
(async () => {
  const opts = { headless: true };
  if (conf.chromium) opts.executablePath = conf.chromium;
  const browser = await chromium.launch(opts);
  const sortie = conf.sortie;
  const erreurs = [], debord = [], echecs = [];
  // socle commun (dépôt coupes-europe, --socle) : servi à la place de /coupes-europe/commun/v1/ ; `sansSocle` : absent (repli)
  const servirSocle = async (ctx, sansSocle) => ctx.route('**/coupes-europe/commun/v1/*', r => {
    const nom = new URL(r.request().url()).pathname.split('/').pop(), f = conf.socle && !sansSocle ? path.join(conf.socle, nom) : null;
    return r.fulfill({ status: 200, contentType: nom.endsWith('.css') ? 'text/css' : 'text/javascript', body: f && fs.existsSync(f) ? fs.readFileSync(f, 'utf8') : '' });
  });
  const nouveauContexte = async (w, h, schema, sansSocle) => {
    const ctx = await browser.newContext({ viewport: { width: w, height: h }, deviceScaleFactor: 1, colorScheme: schema || 'dark' });
    if (!conf.reel) await ctx.clock.setFixedTime(new Date('2026-12-23T12:00:00Z'));   // jeu fictif : « aujourd'hui » fixe
    await servirSocle(ctx, sansSocle);
    await ctx.route('https://flagcdn.com/**', r => r.fulfill({ status: 200, contentType: 'image/svg+xml', body: FLAG_SVG }));
    await ctx.route(/i\.ytimg\.com|youtube-nocookie\.com/, r => r.fulfill({ status: 200, contentType: /ytimg/.test(r.request().url()) ? 'image/svg+xml' : 'text/html', body: FLAG_SVG }));
    await ctx.route('https://pcmmod.com/**', r => r.fulfill({ status: 200, contentType: 'image/svg+xml', body: '<svg xmlns="http://www.w3.org/2000/svg" width="256" height="256"><rect x="22" y="7" width="213" height="242" fill="#e11d48"/></svg>' }));
    const page = await ctx.newPage();
    page.on('console', m => { if (['error', 'warning'].includes(m.type())) erreurs.push(`[console.${m.type()}] ${m.text()} ${m.location().url || ''}`); });
    page.on('pageerror', e => erreurs.push(`[pageerror] ${e.message}`));
    page.on('requestfailed', r => { if (!r.url().includes('flagcdn')) erreurs.push(`[requestfailed] ${r.url()}`); });
    return { ctx, page };
  };
  const archives = conf.archives ? `&archives=${conf.archives}` : '';
  const url = (hash) => conf.reel ? `http://127.0.0.1:${conf.port}/index.html?x=1${archives}${hash || ''}`
                                  : `http://127.0.0.1:${conf.port}/index.html?data=${conf.data}&maillots=tools/fixtures/maillots${hash || ''}`;
  const ok = (nom, cond, detail) => { console.log(cond ? 'OK   ' : 'ECHEC', nom, detail === undefined ? '' : JSON.stringify(detail)); if (!cond) echecs.push(nom); };

  async function pret(page, sel) {
    await page.waitForSelector(sel || '#main_PREMIER .pg, #main_PREMIER .art, #main_PREMIER .jpage, #main_PREMIER .errbox', { timeout: 20000 });
    await page.waitForFunction(() => !document.querySelector('#main_PREMIER .loading, #main_PREMIER [aria-busy="true"]'), null, { timeout: 20000 });
    await page.waitForTimeout(200);
  }
  async function verifie(page, nom) {
    const r = await page.evaluate(() => {
      const pires = [];
      document.querySelectorAll('header.top *, main *, .cm-feuille *, .bnav *').forEach(n => {
        const b = n.getBoundingClientRect();
        if (b.width > 0 && b.right > window.innerWidth + 1 && getComputedStyle(n).position !== 'fixed' && !n.closest('.chips,.subtabs,.secnav,.tbl-wrap,.sr-only,.sr')) pires.push(n.className || n.tagName);
      });
      const d = document.documentElement;
      return { sw: d.scrollWidth, cw: d.clientWidth, pires: pires.slice(0, 5) };
    });
    if (r.sw > r.cw + 1 || r.pires.length) debord.push(`${nom}: scrollWidth=${r.sw} clientWidth=${r.cw} ${r.pires.join(',')}`);
  }
  async function cap(page, nom, suf, opt) {
    opt = opt || {};
    await page.waitForTimeout(250);
    if (opt.defile) { await page.evaluate(() => window.scrollTo(0, document.body.scrollHeight)); await page.waitForTimeout(600); await page.evaluate(() => window.scrollTo(0, 0)); await page.waitForTimeout(250); }
    await verifie(page, nom + suf);
    // capture entière d'une fiche : la feuille est déroulée à plat le temps de l'image
    const plat = opt.plein !== false && await page.evaluate(() => document.body.classList.contains('fe-ouverte'));
    const style = plat ? await page.addStyleTag({ content: 'body > header, #main, .bnav { display: none !important } html, html body { overflow: visible !important } .cm-fond { position: static !important } .cm-feuille { height: auto !important; max-height: none !important; margin: 0 auto } .cm-corps { overflow: visible !important }' }) : null;
    if (process.env.APERCU_SANS_BARRE) await page.addStyleTag({ content: '.bnav, #to-top { display: none !important; }' });   // lecture des captures hautes : barre du bas masquée
    await page.screenshot({ path: `${sortie}/${conf.prefixe}${nom}${suf}.png`, fullPage: opt.plein !== false });
    if (style) await style.evaluate(n => n.remove());
    console.log('capture', `${conf.prefixe}${nom}${suf}.png`);
  }
  async function visite(page, hash, attente) {
    await page.goto(url(hash));
    await pret(page, attente);
  }

  /* ---------- captures de chaque page, à deux largeurs ---------- */
  async function parcours(w, h, suf) {
    const { ctx, page } = await nouveauContexte(w, h);
    const EP = '#epreuve/' + encodeURIComponent(conf.epreuve);
    const pas = conf.reel ? [
      ['01-accueil', '#/', { defile: true }],
      ['02-coureurs', '#coureurs', {}],
      ['03-courses-2018', '#courses/2018', {}],
      ['04-epreuve-tdf', EP, {}],
      ['05-coureur-pogacar', '#coureur/' + conf.coureur, {}],
      ['06-epreuve-tdf-1903', EP, { vers: '#econtent tbody tr:last-child' }],
      ['07-epreuve-tdf-records', EP, { etab: 'records' }],
      ['08-coureur-historique-garin', '#coureur/wd-Q273842', {}],
      ['09a-equipe-movistar-effectif', '#equipe/Q6175', {}],
      ['09b-equipe-movistar-mouvements', '#equipe/Q6175', { qtab: 'mouvements' }],
      ['09c-equipe-movistar-gt', '#equipe/Q6175', { qtab: 'gt' }],
      ['09d-equipe-movistar-historique', '#equipe/Q6175', { qtab: 'historique' }],
      ['09e-equipe-movistar-palmares', '#equipe/Q6175', { qtab: 'palmares' }],
      ['10-equipes-2025', '#equipes/2025', {}],
      ['11-coureur-merlier-equipes', '#coureur/' + conf.coureur2, { onglet: 'carriere' }],
    ] : [
      ['01-accueil', '#/', { defile: true }],
      ['02a-courses-resultats', '#courses/2026', {}],
      ['02b-courses-avenir', '#courses/2027?vue=avenir', {}],
      ['02c-courses-epreuves', '#courses/epreuves', {}],
      ['02d-courses-archive', '#courses/2024', {}],
      ['03a-epreuve', EP, {}],
      ['03b-epreuve-navbox-ouvert', EP, { navbox: true }],
      ['03c-epreuve-records', EP, { etab: 'records' }],
      ['03d-epreuve-maillots', '#epreuve/' + encodeURIComponent('tour des maquettes fictif|FRA'), {}],
      ['07c-coureur-palmares-historique', '#coureur/demo-paul-19961228', { onglet: 'palmares' }],
      ['07d-coureur-historique', '#coureur/wd-Q99900301', {}],
      ['04a-edition-archive', '#course/fx-a24-tour-hc', {}],
      ['04b-edition-en-cours', '#course/fx-tour-test', {}],
      ['05-equipes', '#equipes', {}],
      ['05a-equipe-bravo-effectif', '#equipe/Q99900110', {}],
      ['05b-equipe-bravo-effectif-2023', '#equipe/Q99900110?s=2023', {}],
      ['05c-equipe-bravo-mouvements', '#equipe/Q99900110', { qtab: 'mouvements' }],
      ['05d-equipe-bravo-gt', '#equipe/Q99900110', { qtab: 'gt' }],
      ['05e-equipe-bravo-historique', '#equipe/Q99900110', { qtab: 'historique' }],
      ['05f-equipe-alpha-palmares', '#equipe/Q99900100', { qtab: 'palmares' }],
      ['05g-equipe-alpha-historique-navbox', '#equipe/Q99900100', { qtab: 'historique', navbox: true }],
      ['05h-equipe-saison-sans-lignee', '#equipe/charlie-team-2026', {}],
      ['05i-equipe-saison-palmares', '#equipe/golf-team-2026', { qtab: 'palmares' }],
      ['05j-equipe-selection-nationale', '#equipe/france-2024', {}],
      ['05k-equipe-introuvable', '#equipe/inconnue-2024', {}],
      ['05l-edition-participants-cliquables', '#course/fx-a24-tour-hc', { sub: 'participants' }],
      ['05n-edition-participants-effectifs', '#course/fx-a24-tour-hc', { sub: 'participants', tous: true }],
      ['05m-coureur-parcours-frise', '#coureur/epure-paul-19970711', { onglet: 'carriere' }],
      ['06a-coureurs-liste', '#coureurs', {}],
      ['06b-coureurs-francais-filtre', '#coureurs?nat=FRA', {}],
      ['06c-coureurs-vue-francais', '#coureurs?vue=francais', {}],
      ['07a-coureur', '#coureur/' + conf.coureur, {}],
      ['07b-coureur-palmares', '#coureur/' + conf.coureur, { onglet: 'palmares' }],
      ['08a-classements-uci', '#classements/uci', {}],
      ['08b-classements-saison', '#classements/uci/2024', {}],
      ['08c-classements-fdj', '#classements/fdj', {}],
      ['09-recherche', '#recherche/ebauche', {}],
    ];
    for (const [nom, hash, o] of pas) {
      try {
        await visite(page, hash);
        if (o.navbox) { const d = await page.$('#main_PREMIER details.navbox > summary'); if (d) await d.click(); }
        if (o.onglet) { const b = await page.$(`#rtabs [data-rtab="${o.onglet}"]`); if (b) await b.click(); }
        if (o.qtab) { const b = await page.$(`#qtabs [data-qtab="${o.qtab}"]`); if (b) await b.click(); }
        if (o.sub) { const b = await page.$(`#subtabs [data-sub="${o.sub}"]`); if (b) await b.click(); await page.waitForTimeout(500); }
        if (o.tous) { const b = await page.$('#main_PREMIER [data-action="part-tous"]'); if (b) await b.click(); await page.waitForTimeout(300); }
        if (o.etab) { const b = await page.$(`#etabs [data-etab="${o.etab}"]`); if (b) await b.click(); }
        if (o.vers) { await page.evaluate(sel => document.querySelector(sel).scrollIntoView({ block: 'center' }), o.vers); o.plein = false; }
        await cap(page, nom, suf, o);
      } catch (e) { echecs.push(`capture ${nom}${suf}: ${e.message}`); console.log('ECHEC capture', nom, suf, e.message); }
    }
    if (suf === '-d') {
      // menu horizontal visible, barre du bas absente ; en mobile l'inverse, zones tactiles >= 44 px
      await visite(page, '#/');
      ok('1024 px : menu horizontal visible', await page.evaluate(() => getComputedStyle(document.getElementById('dnav')).display !== 'none'));
      ok('1024 px : barre du bas masquée', await page.evaluate(() => getComputedStyle(document.getElementById('bnav')).display === 'none'));
    } else {
      await visite(page, '#/');
      ok('390 px : barre du bas visible, menu horizontal masqué', await page.evaluate(() => getComputedStyle(document.getElementById('bnav')).display !== 'none' && getComputedStyle(document.getElementById('dnav')).display === 'none'));
      const hs = await page.$$eval('#bnav a', l => l.map(a => Math.round(a.getBoundingClientRect().height)));
      ok('390 px : zones tactiles de la barre du bas >= 44 px', hs.length === 5 && hs.every(x => x >= 44), hs);
      const pos = await page.evaluate(() => { const b = document.getElementById('bnav').getBoundingClientRect(); return Math.round(window.innerHeight - b.bottom); });
      ok('390 px : barre du bas collée en bas', pos === 0, pos);
      const safe = await page.evaluate(() => getComputedStyle(document.getElementById('bnav')).paddingBottom);
      console.log('padding-bas barre (safe-area, 0 hors iPhone) :', safe);
    }
    await ctx.close();
  }
  await parcours(390, 844, '-m');
  await parcours(1024, 800, '-d');

  /* ---------- thème sombre seul, couleur du sport, menu, groupes repliables, zones tactiles ---------- */
  {
    const { ctx, page } = await nouveauContexte(390, 844, 'light');
    await visite(page, '#/');
    const t = await page.evaluate(() => {
      const c = n => getComputedStyle(document.documentElement).getPropertyValue(n).trim();
      const rgb = v => { const e = document.createElement('i'); e.style.color = v; document.body.appendChild(e); const m = getComputedStyle(e).color.match(/[\d.]+/g).map(Number); e.remove(); return m; };
      const lum = v => { const f = x => { x /= 255; return x <= .03928 ? x / 12.92 : Math.pow((x + .055) / 1.055, 2.4); }; const [r, g, b] = rgb(v); return .2126 * f(r) + .7152 * f(g) + .0722 * f(b); };
      const ratio = (a, b) => { const x = lum(a), y = lum(b); return (Math.max(x, y) + .05) / (Math.min(x, y) + .05); };
      const paires = [['--tx', '--bg'], ['--tx2', '--s1'], ['--tx3', '--s1'], ['--tx3', '--s2'], ['--accent', '--bg'], ['--accent', '--s1'], ['--accent', '--s2'], ['--on-accent', '--accent'], ['--fr', '--s1']]
        .map(([a, b]) => [a, b, Math.round(ratio(c(a), c(b)) * 10) / 10]);
      const cats = ['--c-wt', '--c-pro', '--c-fdj', '--c-1', '--c-2', '--c-ch'].map(a => ['#fff', a, Math.round(ratio('#fff', c(a)) * 10) / 10]);
      return { bg: getComputedStyle(document.body).backgroundColor, accent: c('--accent'), jetons: paires.concat(cats), th: document.documentElement.dataset.theme || null,
        btn: !!document.getElementById('theme-btn'), meta: document.querySelector('meta[name="theme-color"]').content, corps: getComputedStyle(document.body).fontSize,
        ombres: [...document.querySelectorAll('.card, .tile, .une')].filter(e => getComputedStyle(e).boxShadow !== 'none').length };
    });
    ok('thème sombre seul, même en préférence claire ; plus de bouton de thème', t.bg === 'rgb(11, 15, 23)' && !t.th && !t.btn && t.meta === '#0b0f17', t);
    ok('couleur du sport jaune, corps 16 px, cartes sans ombre', t.accent === '#ffd21f' && t.corps === '16px' && t.ombres === 0, t);
    ok('contraste WCAG des jetons >= 4,5', t.jetons.every(x => x[2] >= 4.5), t.jetons);
    await ctx.close();
  }
  if (conf.socle) {
    for (const w of [390, 1024]) {
      const { ctx, page } = await nouveauContexte(w, 844);
      for (const h of ['#/', '#coureurs']) {   // le menu est sur la page de fond : une fiche (feuille) le recouvre, comme au football
        await visite(page, h); await page.waitForTimeout(300);
        const b = await page.$eval('#menu-btn', e => { const r = e.getBoundingClientRect(); return { w: Math.round(r.width), h: Math.round(r.height), x: Math.round(r.left), cache: e.hidden, lien: !document.getElementById('lien-foot').hidden }; });
        ok(`${w} ${h} : bouton ☰ à gauche (>= 44 px), lien de repli caché, plus de pastille ⚽`, !b.cache && !b.lien && b.w >= 44 && b.h >= 44 && b.x < 200 && !(await page.evaluate(() => /⚽/.test(document.querySelector('header.top').textContent))), b);
      }
      await page.click('#menu-btn'); await page.waitForTimeout(350);
      const m = await page.evaluate(() => { const d = document.getElementById('cm-tiroir'); return { ouvert: window.Commun.menuOuvert(), txt: d.textContent, ici: (d.querySelector('[aria-current="page"]') || {}).textContent, foot: (d.querySelector('[data-cm-sport="foot"]') || {}).href }; });
      ok(`${w} : tiroir avec les deux sports, Cyclisme surligné`, m.ouvert && /Football/.test(m.txt) && /Cyclisme/.test(m.ici || '') && /\/coupes-europe\/$/.test(m.foot || ''), m);
      if (w === 390) await cap(page, '12-menu', '-m', { plein: false });
      await page.keyboard.press('Escape'); await page.waitForTimeout(300);
      ok(`${w} : Échap ferme le menu, focus rendu au bouton`, await page.evaluate(() => !window.Commun.menuOuvert() && document.activeElement.id === 'menu-btn'));
      await ctx.close();
    }
  } else console.log('INFO  socle commun introuvable (--socle) : menu non essayé, repli seulement');
  {
    const { ctx, page } = await nouveauContexte(390, 844, 'dark', true);   // socle absent : la page reste entière
    await visite(page, '#/');
    const r = await page.evaluate(() => { const a = document.getElementById('lien-foot'); return { btn: document.getElementById('menu-btn').hidden, lien: !a.hidden && a.getBoundingClientRect().height, href: a.getAttribute('href'), corps: !!document.querySelector('#main_PREMIER .jpage') }; });
    ok('sans le socle : ☰ caché, lien vers le football, page utilisable', r.btn && r.lien >= 44 && r.href === '/coupes-europe/' && r.corps, r);
    await ctx.close();
  }
  {
    const { ctx, page } = await nouveauContexte(390, 844);
    const etat = sel => page.$$eval(sel, l => l.map(d => ({ n: d.querySelector('summary span').textContent, o: d.open })));
    await visite(page, conf.reel ? '#courses/2024' : '#courses/2024', '#main_PREMIER .grp-d');
    const mois = await etat('#main_PREMIER details.mois');
    ok('courses : groupées par mois, un seul mois ouvert', mois.length > 0 && mois.filter(x => x.o).length === 1, mois);
    await visite(page, '#courses/2024?cat=WT', '#main_PREMIER .pg');
    ok('courses filtrées : les mois avec résultat sont ouverts', (await etat('#main_PREMIER details.mois')).every(x => x.o));
    await visite(page, '#coureurs?vue=francais', '#main_PREMIER .fr-vue');
    const fr = () => page.$$eval('#main_PREMIER .fr-vue .fr-card', l => l.filter(e => !e.closest('details.nc') && e.offsetParent).length);
    const n10 = await fr(), plus = await page.$('[data-grp="fr-cl"]');
    ok('Français : 10 puis « Voir plus »', n10 <= 10 && (!plus || n10 === 10), n10);
    if (plus) { await plus.click(); await page.waitForTimeout(200); ok('Français : « Voir plus » montre la suite', (await fr()) > 10, await fr()); }
    await visite(page, '#coureur/' + conf.coureur, '#main_PREMIER .art');
    await page.click('#rtabs [data-rtab="palmares"]');
    const pal = await etat('#rcontent details.grp-d');
    ok('palmarès coureur : une année ouverte', pal.length > 0 && pal.filter(x => x.o).length === 1, pal);
    await page.click('[data-action="pal-vic"]');
    ok('palmarès filtré : les années avec résultat sont ouvertes', (await etat('#rcontent details.grp-d')).every(x => x.o));
    await page.click('[data-action="pal-vic"]');
    await page.click('#rtabs [data-rtab="carriere"]');
    const lignes = () => page.$$eval('#rcontent .tbl-wrap:first-of-type tbody tr, #rcontent .pg .tbl-wrap tbody tr', l => l.length);
    const uci = await page.evaluate(() => (state.cr.ent.historique_uci || []).length);
    if (uci) {
      const l10 = await page.$$eval('#rcontent .pg .tbl-wrap', l => l[0].querySelectorAll('tbody tr').length);
      ok('historique UCI : graphique et 10 lignes au plus', (await page.$$('#rcontent svg.spark')).length === 1 && l10 === Math.min(10, uci), [l10, uci]);
      const b = await page.$('[data-grp="uci"]');
      if (b) { await b.click(); ok('historique UCI : « Voir plus » montre tout', (await page.$$eval('#rcontent .pg .tbl-wrap', l => l[0].querySelectorAll('tbody tr').length)) === uci); }
    }
    await visite(page, '#equipes', '#eq-list .grp-d');
    const eq = await etat('#eq-list details');
    ok('équipes : groupées par niveau, un groupe ouvert', eq.length > 1 && eq.filter(x => x.o).length === 1, eq);
    ok('équipes : tous les groupes réunis = le compteur', await page.evaluate(() => document.querySelectorAll('#eq-list .crow').length === parseInt(document.getElementById('eq-count').textContent.replace(/\D/g, ''), 10)));
    await page.fill('#eq-q', 'a'); await page.waitForTimeout(400);
    ok('équipes : la recherche ouvre les groupes qui ont un résultat', (await etat('#eq-list details')).every(x => x.o));
    for (const [h, sel] of [['#coureur/' + conf.coureur, '#rtabs .subtab'], [conf.reel ? '#course/uci-76399' : '#course/fx-a24-tour-hc', '#subtabs .subtabs .subtab'], [conf.reel ? '#equipe/groupama-fdj-2025' : '#equipe/Q99900110', '#qtabs .subtab']]) {
      await visite(page, h, '#main_PREMIER .art'); await page.waitForTimeout(300);
      const n = await page.$$eval(sel, l => l.map(x => x.textContent));
      ok(`${h} : 5 onglets au plus`, n.length > 0 && n.length <= 5, n);
    }
    await visite(page, '#classements/fdj', '#main_PREMIER .pg');
    const noms = await page.$$eval('#main_PREMIER .tbl-rank td.tl', l => l.map(td => td.firstChild.textContent.trim()));
    ok('FDJ United Series : noms en casse normale, sans lien', noms.every(n => n !== n.toUpperCase()) && (await page.$$('#main_PREMIER .tbl-rank a')).length === 0, noms.slice(0, 4));
    ok('noms : particules et composés', await page.evaluate(() => ['Jon BARRENETXEA GOLZARRI', 'Mathieu VAN DER POEL', 'Ben O\'CONNOR', 'Brandon McNULTY', 'Jean-Pierre DRUCKER', 'Arvid DE KLEIJN', 'Søjberg Rasmus PEDERSEN'].map(casseNom).join('|')
      === "Jon Barrenetxea Golzarri|Mathieu Van der Poel|Ben O'Connor|Brandon McNulty|Jean-Pierre Drucker|Arvid De Kleijn|Søjberg Rasmus Pedersen"));
    await visite(page, conf.reel ? '#equipe/groupama-fdj-2025' : '#equipe/Q99900110', '#main_PREMIER .art');
    ok('article d\'équipe : liens et codes sous les onglets', await page.evaluate(() => { const i = document.querySelector('#main_PREMIER .infobox'), t = document.getElementById('qcontent'); return !i || i.getBoundingClientRect().top > t.getBoundingClientRect().top; }));
    await ctx.close();
  }
  {
    const { ctx, page } = await nouveauContexte(390, 844);
    await visite(page, '#/');
    const t = await page.evaluate(() => {   // chrono par équipes : même règle que uci.podium_ttt
      const R = { a: { team: 'Équipe Une' }, b: {}, c: { team: 'France' }, d: {} }, l = (rider_id, rank, time_s) => ({ rider_id, rank, time_s });
      const L = [l('a', 1, 3600), l('b', null, 3600), l('c', 2, 3610), l('d', null, 3610), l('b', 3, 3620)];
      return JSON.stringify(podiumTTT(L, R, 3));
    });
    ok('chrono par équipes : trois équipes, sans libellé = null', t === JSON.stringify([{ rank: 1, name: 'Équipe Une' }, { rank: 2, name: 'France' }, { rank: 3, name: null }]), t);
    await page.evaluate(() => { state.index.latest[1].winner = { name: 'Équipe Inconnue', equipe: true }; routeur({ garder: true }); });
    await page.waitForTimeout(900);
    const w = await page.$$eval('#main_PREMIER .rcard .winner-line', l => { const e = l.find(x => x.textContent.includes('Équipe Inconnue')); return e ? { a: e.querySelectorAll('a').length, f: e.querySelectorAll('.flag').length } : null; });
    ok('accueil : équipe victorieuse sans lien coureur ni drapeau vide', !!w && w.a === 0 && w.f === 0, w);
    if (conf.reel) {
      await visite(page, '#courses/2012', '#main_PREMIER .pg');
      await visite(page, '#course/uci-45580', '#main_PREMIER .art'); await page.waitForTimeout(1500);
      const pod = await page.$$eval('#podium-slot .pod .nm', l => l.map(e => e.textContent.trim()));
      ok('Mondiaux par équipes 2012 : podium d\'équipes', pod.join('|') === 'Omega Pharma-Quickstep|BMC Racing Team|ORICA GreenEDGE', pod);
      await visite(page, '#course/uci-45053/1', '#main_PREMIER .art'); await page.waitForTimeout(1500);
      const v = await page.$eval('#main_PREMIER .stage-head .sc-win', e => e.textContent.replace(/\s+/g, ' ').trim());
      ok('Tirreno 2012, étape 1 : l\'équipe est le vainqueur', v.includes('Greenedge Cycling Team'), v);
    }
    await ctx.close();
  }
  for (const w of [360, 390]) {   // zones tactiles : hauteur de l'élément ou de sa zone étendue (::after) >= 44 px
    const { ctx, page } = await nouveauContexte(w, 844);
    const petites = [];
    for (const [h, onglet] of [['#/'], ['#courses'], ['#courses?vue=avenir'], ['#courses/epreuves'], ['#classements/uci'], ['#classements/fdj'], ['#coureurs'], ['#coureurs?vue=francais'], ['#equipes'], ['#recherche/martin'],
      ['#coureur/' + conf.coureur], ['#coureur/' + conf.coureur, '#rtabs [data-rtab="stats"]'], ['#coureur/' + conf.coureur, '#rtabs [data-rtab="carriere"]'], ['#epreuve/' + encodeURIComponent(conf.epreuve)],
      [conf.reel ? '#course/uci-76399' : '#course/fx-a24-tour-hc'], [conf.reel ? '#equipe/groupama-fdj-2025' : '#equipe/Q99900110']]) {
      await visite(page, h); await page.waitForTimeout(250);
      if (onglet) { const b = await page.$(onglet); if (b) await b.click(); await page.waitForTimeout(250); }
      const p = await page.evaluate(() => [...document.querySelectorAll('header.top a, header.top button, .bnav a, #main_PREMIER a[href], #main_PREMIER button, #main_PREMIER summary, #main_PREMIER select, #main_PREMIER input')]
        .filter(e => e.getClientRects().length && !e.closest('.credit, .src-page p, details:not([open]) > :not(summary)') && getComputedStyle(e).visibility !== 'hidden')
        .map(e => { const r = e.getBoundingClientRect(), a = getComputedStyle(e, '::after'); let h = Math.max(r.height, a.position === 'absolute' ? parseFloat(a.height) || 0 : 0);
          const s = e.matches('.stretch') && e.closest('.lk'); if (s) h = Math.max(h, s.getBoundingClientRect().height);
          return { h: Math.round(h), quoi: (e.className || e.tagName) + ' ' + (e.textContent || '').trim().slice(0, 25) }; })
        .filter(x => x.h < 43.5));
      if (p.length) petites.push([h, onglet || '', p.length, p.slice(0, 4)]);
    }
    ok(`${w} px : zones tactiles d'au moins 44 px`, !petites.length, petites);
    await ctx.close();
  }

  /* ---------- navigation, retour arrière, anciennes URL (mobile) ---------- */
  if (!conf.reel) {
    const { ctx, page } = await nouveauContexte(390, 844);
    const hash = () => page.evaluate(() => location.hash);
    const accueil = async () => ['', '#/'].includes(await hash());
    const titre = () => page.title();
    await visite(page, '#/');
    ok('accueil : titre', (await titre()) === 'Cyclisme', await titre());
    // accueil refondu (étape 4a) : bandeau, résumés repliés, maillots + crédit, tuiles de compteurs
    await page.waitForTimeout(900);
    ok('accueil : bandeau « À la une » présent', (await page.$$('#main_PREMIER .jpage .une')).length === 1);
    ok('accueil : résumés repliés par défaut', (await page.$$eval('#main_PREMIER details.resume', l => l.length > 0 && l.every(d => !d.open))));
    ok('accueil : carte de résultat à filet de catégorie', await page.$$eval('#main_PREMIER .rcard', l => l.length > 0 && l.every(c => c.style.getPropertyValue('--cat').includes('--c-'))));
    ok('accueil : barre du jour « Aujourd\'hui », jour sans course -> prochaines courses et derniers résultats', (await page.$eval('#jb-lib', e => e.textContent)) === "Aujourd'hui" && /Aucune course ce jour-là/.test(await page.$eval('#jour', e => e.textContent)) && /dans \d+ jours/.test(await page.$eval('#jour', e => e.textContent)));
    const nbMj = await page.$$eval('#main_PREMIER .mjs img.mj', l => l.filter(i => i.complete && i.naturalWidth > 0).length);
    console.log('INFO  accueil : maillots affichés', nbMj);
    ok('accueil : aucun crédit hors de « Sources et méthode »', (await page.$$('#b-credit, #fiche-credit, .foot-credits, footer#foot')).length === 0);
    const h0 = await hash();
    await page.click('#main_PREMIER details.resume summary');
    ok('accueil : clic sur « Résumé » ouvre sans naviguer', (await page.$eval('#main_PREMIER details.resume', d => d.open)) && (await hash()) === h0, await hash());
    await page.click('#main_PREMIER details.resume summary');
    // dernier maillot connu : nom mineur repris, changement d'identité complet et équipe réserve jamais confondus
    const dm = await page.evaluate(() => {
      const T = [["Alpha - Beta", "ALB", "alpha-beta", { 2024: 1, 2025: 2 }], ["Alpha - Beta Development", "ALD", "alpha-beta-development", { 2026: 3 }],
        ["Gamma", "GAM", "gamma", { 2026: 4 }], ["Gamma", "GA2", "gamma", { 2026: 5 }], ["Plus - Delta", "PLD", "plus-delta", { 2026: 6 }]];
      const f = (...a) => (dernierMaillot(T, ...a) || {}).m || 0;
      return [f("Alpha - Beta", 2027, []), f("Alpha - Omega", 2027, ["ALB"]), f("Omega Team", 2027, ["ALB"]), f("Alpha Beta Pro Cycling", 2026, []),
        f("Gamma", 2027, []), f("Gamma", 2027, ["GA2"]), f("Delta Racing", 2027, []), f("Alpha - Beta", 2020, []), f("Zeta - Beta", 2026, [], new Set(["alpha-beta-2025"]))].join();
    });
    ok('dernier maillot connu : règle de reprise', dm === '2,2,0,2,0,5,0,1,2', dm);
    // mécanisme des maillots : le jeu fictif n'a aucune équipe gagnante de l'accueil dans maillots/index.json, on en place une (Bravo Cycling = FX2) puis on redessine
    await page.evaluate(() => { state.index.latest[1].winner.team = 'Bravo Cycling'; routeur({ garder: true }); });
    await page.waitForSelector('#main_PREMIER .jpage .rcard'); await page.waitForTimeout(900);
    const mj2 = await page.$$eval('#main_PREMIER .mjs img.mj', l => l.filter(i => i.complete && i.naturalWidth > 0).length);
    ok('accueil : maillot WorldDB affiché devant l\'équipe', mj2 >= 1, mj2);
    await visite(page, '#/'); await page.waitForTimeout(500);
    await page.click('#main_PREMIER .jpage .une'); await page.waitForSelector('#main_PREMIER .art');
    ok('accueil : clic sur le bandeau -> #course/<id>', (await hash()).startsWith('#course/fx-tour-test'), await hash());
    await page.goBack(); await page.waitForSelector('#main_PREMIER .jpage'); await page.waitForTimeout(300);
    // carte d'un dernier résultat -> édition -> retour
    await page.evaluate(() => window.scrollTo(0, 300)); await page.waitForTimeout(150);
    const y0 = await page.evaluate(() => Math.round(window.scrollY));
    await page.evaluate(() => document.querySelector('#main_PREMIER .jpage .rcard .rc-head a').click()); await page.waitForSelector('#main_PREMIER .art .podium, #main_PREMIER .art .stage-head, #main_PREMIER .art .card');
    ok('carte -> #course/...', (await hash()).startsWith('#course/'), await hash());
    ok('édition : titre de document', (await titre()).endsWith('· Cyclisme') && (await titre()) !== 'Cyclisme', await titre());
    ok("édition : plus de fil d'Ariane (bouton retour)", (await page.$$('.crumbs')).length === 0 && await page.$eval('.cm-croix', e => e.getBoundingClientRect().width > 0));
    await page.goBack(); await page.waitForSelector('#main_PREMIER .jpage'); await page.waitForTimeout(400);
    const y1 = await page.evaluate(() => Math.round(window.scrollY));
    ok('retour -> accueil, défilement restauré', (await accueil()) && Math.abs(y1 - y0) < 40, { hash: await hash(), y0, y1 });
    // menu bas : Courses -> Épreuves -> épreuve -> coureur -> retours
    await page.click('#bnav a[data-nav="courses"]'); await pret(page);
    ok('menu Courses', (await hash()) === '#courses', await hash());
    await page.click('[data-cgo*="epreuves"]'); await pret(page, '#ep-list .crow');
    ok('vue Épreuves (replace)', (await hash()).startsWith('#courses/epreuves'), await hash());
    await page.fill('#ep-q', 'demonstration'); await page.waitForTimeout(250);
    ok('recherche épreuve filtre la liste', (await page.$$('#ep-list .crow')).length === 1, await page.$$eval('#ep-list .crow .nm', l => l.map(x => x.textContent)));
    ok('recherche épreuve dans le hash', (await hash()).includes('q=demonstration'), await hash());
    await page.click('#ep-list .crow'); await pret(page, '#main_PREMIER .art');
    ok('épreuve ouverte', (await hash()).startsWith('#epreuve/'), await hash());
    ok('épreuve : titre', /Omloop de/.test(await titre()), await titre());
    await page.goBack(); await pret(page, '#ep-list');
    ok('retour -> liste filtrée conservée', (await hash()).includes('q=demonstration') && (await page.$eval('#ep-q', e => e.value)) === 'demonstration', await hash());
    await page.goBack(); await pret(page, '#main_PREMIER .jpage');
    ok('retour -> accueil (le changement de vue n\'a pas créé d\'entrée d\'historique)', await accueil(), await hash());
    // filtre en page ne pollue pas l'historique : accueil -> coureurs, filtre FRA, retour = accueil
    await page.click('#bnav a[data-nav="coureurs"]'); await pret(page, '#co-list .crow');
    await page.click('[data-cgo*="nat=FRA"]'); await pret(page, '#co-list .crow');
    ok('filtre Français dans le hash', (await hash()).includes('nat=FRA'), await hash());
    const nFr = await page.$$eval('#co-list .crow', l => l.length), nTous = 0;
    ok('filtre Français : lignes FR seulement', (await page.$$('#co-list .crow:not(.fr)')).length === 0 && nFr > 0, nFr);
    await page.goBack(); await pret(page, '#main_PREMIER .jpage');
    ok("un filtre ne crée pas d'entrée d'historique", await accueil(), await hash());
    // lien profond ntfy
    await visite(page, '#course/fx-tour-test/7', '#main_PREMIER .art');
    // résumé vidéo (docs/regles/videos.md) : lecteur chargé au toucher seulement, repli vers YouTube, aucune vidéo sur les classements finaux
    const vid = () => page.evaluate(() => { const v = [...document.querySelectorAll('.art')].pop(), b = [...v.querySelectorAll('.vid-bloc')], e = b[0] && b[0].querySelector('.vid-ecran'), f = b[0] && b[0].querySelector('iframe'); return { n: b.length, balise: e && e.tagName, h: e && e.offsetHeight, w: e && e.offsetWidth, href: e && e.getAttribute('href'), pied: b[0] && b[0].querySelector('.vid-pied').innerText, src: f && f.src }; });
    await page.waitForSelector('.vid-bloc');
    let V = await vid();
    ok('étape avec vidéo : bloc, bouton de lecture >= 200 x 200, pas de lecteur chargé', V.n === 1 && V.balise === 'BUTTON' && V.h >= 200 && V.w >= 200 && !V.src && /Résumé vidéo · Eurosport/.test(V.pied), V);
    await page.locator('.vid-bloc').first().screenshot({ path: path.join(sortie, 'video-etape.png') }); await page.screenshot({ path: path.join(sortie, 'video-fiche.png') });
    await page.locator('button.vid-ecran').last().click(); V = await vid();
    ok('vidéo : lecteur sans cookie au toucher', /^https:\/\/www\.youtube-nocookie\.com\/embed\/AAAAAAAAAAA\?/.test(V.src || ''), V);
    await visite(page, '#course/fx-tour-test/6', '#main_PREMIER .art'); await page.waitForTimeout(300); V = await vid();
    ok('vidéo non lisible dans la page : lien YouTube, derniers kilomètres, langue', V.balise === 'A' && /watch\?v=BBBBBBBBBBB/.test(V.href) && /Derniers kilomètres · TNT Sports · en anglais/.test(V.pied), V);
    await visite(page, '#course/fx-tour-test/5', '#main_PREMIER .art'); await page.waitForTimeout(300);
    ok('étape sans vidéo : rien', (await vid()).n === 0 && await page.evaluate(() => getComputedStyle(document.getElementById('video-slot')).display === 'none'));
    await visite(page, '#course/fx-classique-paves', '#main_PREMIER .art'); await page.waitForTimeout(300);
    ok("course d'un jour : vidéo", (await vid()).n === 1, await vid());
    await visite(page, '#course/fx-tour-test/7', '#main_PREMIER .art');
    ok('lien profond #course/<id>/<étape>', await page.evaluate(() => !!document.querySelector('.stage-chip.active')) && (await hash()) === '#course/fx-tour-test/7', await hash());
    // anciennes URL
    await page.goto(`http://127.0.0.1:${conf.port}/index.html?data=${conf.data}&archive=2024`); await pret(page);
    ok('ancienne URL ?archive=2024', (await hash()) === '#courses/2024' && !(await page.evaluate(() => location.search)).includes('archive'), { h: await hash(), s: await page.evaluate(() => location.search) });
    ok('?archive=2024 : saison 2024 affichée', (await page.$eval('#cs-saison', e => e.options[e.selectedIndex].text)).startsWith('2024'));
    await page.goto(`http://127.0.0.1:${conf.port}/index.html?data=${conf.data}&saison=2027`); await pret(page);
    ok('ancienne URL ?saison=2027', (await hash()) === '#courses/2027', await hash());
    // page inconnue
    await visite(page, '#nimportequoi', '#main_PREMIER .pg');
    ok('page introuvable', (await page.$eval('#main_PREMIER', e => e.textContent)).includes("n'existe pas"));
    // recherche : saisie -> hash, résultat -> coureur, retour = recherche
    await visite(page, '#recherche');
    await page.fill('#sr-q', 'paul epure'); await page.waitForSelector('#sr-body .sr-item.nav');
    ok('recherche : hash mis à jour', (await hash()) === '#recherche/paul%20epure', await hash());
    await page.click('#sr-body .sr-item.nav'); await pret(page, '#main_PREMIER .art');
    ok('résultat -> coureur', (await hash()).startsWith('#coureur/'), await hash());
    await page.goBack(); await page.waitForSelector('#sr-body .sr-item.nav');
    ok('retour -> recherche conservée', (await page.$eval('#sr-q', e => e.value)) === 'paul epure', await hash());
    // équipes : miroir JS de netutil.slugify (couples de docs/SPEC.md §4.5, constante encyclopedie.COUPLES_SLUG), redirection, liens
    const couples = [["Groupama - FDJ", "groupama-fdj"], ["Arkea-B&B Hotels", "arkea-b-b-hotels"], ["Team Dauner D&DQ | Akkon", "team-dauner-d-dq-akkon"],
      ["Amore E Vita | P:", "amore-e-vita-p"], ["Canel's - Java", "canel-s-java"], ["Akros - Excelsior - Thömus", "akros-excelsior-thomus"],
      ["Aviludo - Louletano - Loulé", "aviludo-louletano-loule"], ["7ELEVEN Cliqq - AIR21 by Roadbike Philippines", "7eleven-cliqq-air21-by-roadbike-philippines"],
      ["AP Hotels & Resorts /tavira/ SC Farense", "ap-hotels-resorts-tavira-sc-farense"], ["Pauwels Sauzen – Bingoal", "pauwels-sauzen-bingoal"],
      ["Lubelskie Perła Polski", "lubelskie-pera-polski"], ["RAD-NET OßWALD", "rad-net-owald"], ["Heizomat RAD-Net.de", "heizomat-rad-net-de"], ["", ""], ["---", ""]];
    await visite(page, '#/');
    const slugs = await page.evaluate(c => c.map(([n]) => slugEquipe(n)), couples);
    ok('miroir JS de netutil.slugify : couples du SPEC', couples.every(([, att], i) => slugs[i] === att), couples.map(([n, att], i) => [n, att, slugs[i]]).filter(x => x[1] !== x[2]));
    ok('id équipe-saison depuis un libellé brut', await page.evaluate(() => idEquipeSaison("Groupama - FDJ", 2025) === "groupama-fdj-2025" && idEquipeSaison("---", 2025) === null));
    await visite(page, '#equipe/bravo-cycling-2023', '#main_PREMIER .art');
    ok("équipe-saison d'une lignée : redirigée vers la lignée", (await hash()) === '#equipe/Q99900110?s=2023', await hash());
    ok('lignée : titre', /^Bravo Cycling/.test(await titre()), await titre());
    ok('article de lignée : maillot WorldDB dans l\'infobox', (await page.$$('#tete_PREMIER .hero-maillot img')).length === 1);
    ok('article : source du maillot en info (title / data-src)', (await page.$$('#tete_PREMIER .hero-maillot img[data-src="WorldDB"]')).length === 1);
    ok('lignée : sélecteur de saison sur 2023', (await page.$eval('#eq-an', e => e.options[e.selectedIndex].text)) === 'Saison 2023');
    await page.selectOption('#eq-an', { index: 0 }); await page.waitForTimeout(300);
    ok("changement de saison : route remplacée", (await hash()).startsWith('#equipe/Q99900110?s=') && (await page.$$('#qtabs .subtab')).length >= 3, await hash());
    ok("lignée : coureur cliquable dans l'effectif", (await page.$$('#qcontent [data-rider]')).length > 0);
    await visite(page, '#equipe/charlie-team-2026', '#main_PREMIER .art');
    ok('équipe-saison sans lignée : pas de redirection', (await hash()) === '#equipe/charlie-team-2026', await hash());
    ok('équipe-saison sans lignée : « Même nom en » avec liens', (await page.$$('.meme-nom a')).length >= 1, await page.$$eval('.meme-nom a', l => l.map(a => a.getAttribute('href'))));
    await visite(page, '#equipe/france-2024', '#main_PREMIER .art');
    ok('article sélection nationale : tenue de l\'équipe nationale', (await page.$$('#tete_PREMIER .hero-maillot img')).length === 1);
    await visite(page, '#equipe/golf-team-2024', '#main_PREMIER .art');
    ok('article : même nom, code UCI différent = dernier maillot connu', (await page.$$('#tete_PREMIER .hero-maillot img')).length === 1);
    await visite(page, '#equipe/zzz-2024', '#main_PREMIER .pg');
    ok('équipe inconnue : message propre', (await page.$eval('#main_PREMIER', e => e.textContent)).includes('introuvable'));
    await visite(page, '#equipes', '#eq-list .crow');
    await page.click('#eq-list details[open] a.crow'); await pret(page, '#main_PREMIER .art');
    ok('liste des équipes -> article', (await hash()).startsWith('#equipe/'), await hash());
    await visite(page, '#course/fx-a24-tour-hc', '#main_PREMIER .art');
    await page.waitForTimeout(400);
    ok('course : maillots distinctifs PCM Mod de l\'année dans le bloc Maillots', (await page.$$('.jerseys .jimg.pcm img')).length === 4, (await page.$$('.jerseys .jimg img')).length);
    await visite(page, '#epreuve/' + encodeURIComponent('tour des maquettes fictif|FRA'), '#main_PREMIER .art');
    ok('épreuve : maillots distinctifs PCM Mod dans l\'infobox', (await page.$$('#main_PREMIER .ep-maillots figure.pcm img')).length === 4 && (await page.$$('#main_PREMIER .ep-maillots img[data-src="PCM Mod"]')).length === 4);
    await visite(page, '#epreuve/' + encodeURIComponent('omloop de demonstration fictif|BEL'), '#main_PREMIER .art');
    ok('épreuve sans correspondance : pas de maillots', (await page.$$('#main_PREMIER .ep-maillots')).length === 0);
    // ---- étape 4d : bandeau d'équipe et bandeau d'épreuve ----
    const bandeauEq = async (id) => {
      await visite(page, '#equipe/' + id, '#main_PREMIER .art');
      return page.evaluate(() => {
        const b = document.querySelector('#tete_PREMIER .fe-id.eq-ban'), ib = document.querySelector('#main_PREMIER .infobox'), txt = e => (e ? e.textContent : '');
        const h1 = b && b.querySelector('h1'), nom = txt(h1).trim();
        const ibTxt = txt(ib), pays = txt(b && b.querySelector('.art-sub')).trim();
        const niveaux = [...(b ? b.querySelectorAll('.hero-pills .pill') : [])].map(e => e.textContent.trim());
        return { ban: !!b, h1: !!h1 && !!nom, maillot: b ? b.querySelectorAll('.hero-maillot img').length : 0, logo: b ? b.querySelectorAll('.hero-logo img').length : 0,
          doublons: [pays && ibTxt.includes(pays) ? 'pays' : '', nom && [...(ib ? ib.querySelectorAll('dd') : [])].some(d => d.textContent.trim() === nom) ? 'nom' : '',
            niveaux.some(n => /WorldTeam|ProTeam|Continentale/.test(n) && ibTxt.includes(n)) ? 'niveau' : ''].filter(Boolean),
          sels: document.querySelectorAll('#eq-an').length, selDansBan: document.querySelectorAll('#tete_PREMIER #eq-an').length, selDansOnglet: document.querySelectorAll('#qcontent #eq-an').length,
          creds: document.querySelectorAll('#fiche-credit').length, cred: (document.getElementById('fiche-credit') || {}).textContent,
          solo: document.querySelector('#main_PREMIER .rpage').classList.contains('solo'), aside: !!document.querySelector('#main_PREMIER .rside'), ibVide: ib ? !ib.textContent.trim() : null };
      });
    };
    for (const [id, attendu] of [['Q99900110', { maillot: true }], ['Q99900100', {}], ['charlie-team-2026', {}], ['golf-team-2026', {}], ['france-2024', { maillot: true }]]) {
      const b = await bandeauEq(id);
      ok(`équipe ${id} : bandeau avec h1`, b.ban && b.h1, b);
      if (attendu.maillot) ok(`équipe ${id} : maillot dans le bandeau`, b.maillot === 1, b); else console.log('INFO ', id, ': bandeau, maillot', b.maillot, 'logo', b.logo);
      ok(`équipe ${id} : aucun fait du bandeau répété dans l'infobox`, b.doublons.length === 0, b);
      ok(`équipe ${id} : sélecteur de saison au plus une fois, dans le bandeau (jamais dans l'onglet)`, b.sels <= 1 && b.sels === b.selDansBan && b.selDansOnglet === 0, b);
      ok(`équipe ${id} : aucun crédit de maillot sur la page`, b.creds === 0, b);
      ok(`équipe ${id} : infobox vide => une colonne centrée (pas d'aside)`, b.solo === !b.aside, b);
    }
    {
      await visite(page, '#equipe/Q99900110?s=2023', '#main_PREMIER .art');
      const n0 = await page.evaluate(() => history.length);
      await page.selectOption('#eq-an', { index: 0 }); await page.waitForTimeout(300);
      const h = await hash(), n1 = await page.evaluate(() => history.length);
      ok("équipe : changer de saison met ?s= dans le hash, sans entrée d'historique", /^#equipe\/Q99900110\?s=\d{4}$/.test(h) && !h.endsWith('s=2023') && n1 === n0, { h, n0, n1 });
      ok('équipe : la saison choisie est celle du sélecteur', await page.$eval('#eq-an', e => e.options[e.selectedIndex].text === 'Saison ' + new URLSearchParams(location.hash.split('?')[1]).get('s')));
      await visite(page, '#equipe/Q99900100', '#main_PREMIER .art');
      await page.click('#qtabs [data-qtab="palmares"]'); await page.waitForTimeout(250);
      const pal = await page.evaluate(() => ({ cartes: document.querySelectorAll('#qcontent .res').length, r1: document.querySelectorAll('#qcontent .res .rk.r1').length, filet: [...document.querySelectorAll('#qcontent .res')].filter(e => e.getAttribute('style') && e.getAttribute('style').includes('--cat:var(--c-')).length, grp: document.querySelectorAll('#qcontent .grp-d').length }));
      ok("équipe : palmarès en cartes à pastille de rang, regroupées par année", pal.cartes > 0 && pal.r1 === pal.cartes && pal.grp > 0, pal);
      console.log('INFO ', 'palmarès équipe : cartes à filet de catégorie', pal.filet, '/', pal.cartes);
      await visite(page, '#equipe/Q99900110', '#main_PREMIER .art'); await page.click('#qtabs [data-qtab="mouvements"]'); await page.waitForTimeout(250);
      const mv = await page.evaluate(() => { const c = e => getComputedStyle(e).color; const i = document.querySelector('#qcontent .mv-col.in h3'), o = document.querySelector('#qcontent .mv-col.out h3'), col = document.querySelector('#qcontent .mv-col');
        return { i: i && c(i), o: o && c(o), carte: col ? getComputedStyle(col).borderTopWidth : null }; });
      ok('équipe : mouvements en cartes, en-têtes arrivées / départs colorés', !!mv.i && !!mv.o && mv.i !== mv.o && mv.carte === '1px', mv);
      await visite(page, '#equipe/Q99900110', '#main_PREMIER .art');
      const eff = await page.evaluate(() => ({ vic: [...document.querySelectorAll('#qcontent tbody tr')].map(r => r.lastElementChild).filter(td => /^\d+$/.test(td.textContent.trim())).every(td => td.querySelector('b')) }));
      ok('équipe : effectif, victoires > 0 en gras', eff.vic, eff);
      const tj = await page.evaluate(() => { const t = [...document.querySelectorAll('#main_PREMIER .kpis .tile')].find(e => /Victoires/.test(e.textContent)); const v = t ? parseInt(t.querySelector('b').textContent, 10) : 0; return { tuile: !!t, v, jaune: t ? t.classList.contains('t-jaune') : null }; });
      ok('équipe : tuile des victoires en jaune si > 0 (sinon neutre)', !tj.tuile || (tj.v > 0) === !!tj.jaune, tj);
    }
    {
      const EPR = '#epreuve/' + encodeURIComponent(conf.epreuve);
      await visite(page, EPR, '#main_PREMIER .art'); await page.waitForTimeout(300);
      const e = await page.evaluate(() => {
        const b = document.querySelector('#tete_PREMIER .fe-id.id-epreuve'), ib = document.querySelector('#main_PREMIER .infobox'), jeton = b && b.closest('.cm-feuille.fe-cat') && b.closest('.cm-feuille').getAttribute('style');
        const sub = b ? b.querySelector('.art-sub').textContent : '';
        const th = [...document.querySelector('#econtent tbody tr').querySelectorAll('.pal-p .dot')].map(d => d.className), l0 = document.querySelector('#econtent tbody tr'), l1 = document.querySelectorAll('#econtent tbody tr')[1];
        const fond = tr => tr ? getComputedStyle(tr.children[1]).backgroundColor : null, fp = tr => tr ? getComputedStyle(tr.children[0]).backgroundColor : null;
        return { ban: !!b, h1: !!(b && b.querySelector('h1').textContent.trim()), jeton, sub, ibDoublon: !!(ib && [...ib.querySelectorAll('dt')].some(d => /Pays|Classe actuelle|Éditions/.test(d.textContent))),
          dots: th, derniere: l0 && l0.classList.contains('tr-last'), fond0: fond(l0), fond1: fond(l1), fp0: fp(l0), tuiles: [...document.querySelectorAll('#main_PREMIER .kpis .tile')].map(t => [t.querySelector('small').textContent, t.classList.contains('t-jaune')]),
          creds: document.querySelectorAll('#fiche-credit').length, cred: (document.getElementById('fiche-credit') || {}).textContent, imgs: document.querySelectorAll('#main_PREMIER .ep-maillots img').length,
          solo: document.querySelector('#main_PREMIER .rpage').classList.contains('solo'), aside: !!document.querySelector('#main_PREMIER .rside') };
      });
      ok("épreuve : bandeau coloré avec h1, couleur de catégorie par jeton (--cat)", e.ban && e.h1 && /--cat:\s*var\(--(c-[a-z0-9]+|accent)\)/.test(e.jeton || ''), e);
      ok("épreuve : bandeau = pays, éditions et période ; rien de répété dans l'infobox", /édition/.test(e.sub) && !e.ibDoublon, e);
      ok("épreuve : palmarès, vainqueur en gras puis 2e et 3e, pastilles or / argent / bronze", e.dots.join(' ') === 'dot r1 dot r2 dot r3', e.dots);
      ok("épreuve : dernière édition du palmarès mise en valeur (fond différent de la ligne suivante)", e.derniere && e.fond0 !== e.fond1 && e.fp0 !== 'rgba(0, 0, 0, 0)', e);
      ok("épreuve : aucun crédit hors de « Sources et méthode »", e.creds === 0, e);
      ok("épreuve : infobox vide => une colonne centrée", e.solo === !e.aside, e);
      ok("épreuve : tuile du coureur le plus titré en jaune (jamais celle du pays)", e.tuiles.every(([l, j]) => (/Coureur/.test(l)) === j), e.tuiles);
      await visite(page, EPR, '#main_PREMIER .art'); await page.click('#etabs [data-etab="records"]'); await page.waitForTimeout(250);
      const rc = await page.evaluate(() => ({ cartes: document.querySelectorAll('#econtent .rec-card').length, h: document.querySelectorAll('#econtent .rec-card > h2.h-sec').length }));
      ok("épreuve : records en cartes à titre h2.h-sec", rc.cartes > 0 && rc.cartes === rc.h, rc);
      await visite(page, '#epreuve/' + encodeURIComponent('tour des maquettes fictif|FRA'), '#main_PREMIER .art');
      ok('épreuve avec maillots : images PCM Mod', (await page.$$('#main_PREMIER .ep-maillots img[data-src="PCM Mod"]')).length > 0 && (await page.$$('#fiche-credit')).length === 0);
    }
    await visite(page, '#course/fx-a24-tour-hc', '#main_PREMIER .art');
    await page.click('#subtabs [data-sub="participants"]'); await page.waitForTimeout(600);
    const liensEq = await page.$$eval('#table .team-head a.tlink', l => l.map(a => a.getAttribute('href')));
    ok("participants : titre d'équipe cliquable (équipe existante seulement)", liensEq.length > 0 && liensEq.every(h => h.startsWith('#equipe/')), liensEq);
    ok('participants : cartes repliées par défaut', (await page.$$('#table .team-card .rows')).length === 0);
    ok('participants : logo de lignée affiché (saison sous le nom actuel)', (await page.$$('#table .tc-logo:not(.maillot) img')).length > 0);
    const mail = await page.$$eval('#table .team-card', l => l.map(c => [c.querySelector('.tn').textContent.trim(), !!c.querySelector('.tc-logo.maillot img')]));
    const aMaillot = n => (mail.find(x => x[0] === n) || [])[1];
    ok('participants : maillot WorldDB (même nom, même code)', aMaillot('Victor Team') === true && aMaillot('Bravo Cycling') === true, mail);
    ok('participants : même nom, code UCI différent = dernier maillot connu', aMaillot('Golf Team') === true);
    ok('participants : tenue de l\'équipe nationale pour une sélection', aMaillot('France') === true);
    ok('participants : tenue nationale PCM Mod', (await page.$$eval('#table .team-card', l => l.filter(c => c.querySelector('.tn').textContent.trim() === 'France' && c.querySelector('.maillot.pcm')).length)) === 1);
    const pcm = await page.$$eval('#table .team-card', l => l.filter(c => c.querySelector('.tc-logo.maillot.pcm img')).map(c => c.querySelector('.tn').textContent.trim()));
    ok('participants : maillot PCM Mod de la saison (code UCI départagé par le nom ; table manuelle)', pcm.filter(n => n !== 'France').sort().join() === 'Hôtel Cycling,Écho Cycling', pcm);
    ok('participants : aucun paragraphe d\'explication ni crédit sous la liste', (await page.$$('#table .tbl-note')).length === 0);
    await page.click('#table .team-card .tc-tog'); await page.waitForTimeout(200);
    ok('participants : un clic ouvre une carte', (await page.$$('#table .team-card.ouvert .rows .row')).length > 0 && (await page.$$('#table .team-card.ouvert')).length === 1);
    await page.click('[data-action="part-tous"]'); await page.waitForTimeout(200);
    ok('participants : « Effectifs » ouvre toutes les cartes', await page.$$eval('#table .team-card', l => l.length > 1 && l.every(c => c.classList.contains('ouvert'))));
    await page.click('[data-action="part-tous"]'); await page.waitForTimeout(200);
    ok('participants : « Effectifs » referme tout', (await page.$$('#table .team-card.ouvert')).length === 0);
    await visite(page, '#recherche/bravo', '#sr-body .sr-item');
    ok('recherche : équipes et lignées cliquables', (await page.$$eval('#sr-body .sr-item.nav[data-sr="l"], #sr-body .sr-item.nav[data-sr="e"]', l => l.length)) > 0);
    await page.click('#sr-body .sr-item.nav[data-sr="l"]'); await pret(page, '#main_PREMIER .art');
    ok('résultat lignée -> article', (await hash()).startsWith('#equipe/Q'), await hash());
    await visite(page, '#coureurs', '#co-list .crow');
    ok('annuaire : équipe cliquable', (await page.$$('#co-list .crow .tlink')).length > 0);
    // retour arrière sur coureur -> édition -> épreuve
    await visite(page, '#coureur/epure-paul-19970711', '#main_PREMIER .art .tile');
    await page.click('[data-rtab="palmares"]'); await page.waitForSelector('.res');
    await page.click('.res'); await pret(page, '#main_PREMIER .art');
    ok('palmarès -> édition', (await hash()).startsWith('#course/'), await hash());
    await page.goBack(); await page.waitForSelector('#main_PREMIER .art #rcontent .res');
    ok('retour -> coureur', (await hash()).startsWith('#coureur/'), await hash());
    await ctx.close();
  }

  /* ---------- mesures sur la liste des coureurs (données réelles) ---------- */
  if (conf.reel) {
    const { ctx, page } = await nouveauContexte(390, 844);
    const reponses = [];
    page.on('response', async r => { if (r.url().includes('coureurs/index.json')) { try { const b = await r.body(); reponses.push({ octets: b.length, enc: r.headers()['content-encoding'] || '' }); } catch (e) {} } });
    const t0 = Date.now();
    await page.goto(url('#coureurs'));
    await page.waitForSelector('#co-list .crow', { timeout: 60000 });
    const t1 = Date.now();
    const n = await page.evaluate(() => document.getElementById('co-count').textContent);
    console.log('MESURE liste des coureurs : première ligne affichée après', t1 - t0, 'ms ;', n, ';', JSON.stringify(reponses));
    const t2 = Date.now();
    await page.fill('#co-q', 'pogacar'); await page.waitForFunction(() => document.querySelectorAll('#co-list .crow').length > 0 && document.querySelectorAll('#co-list .crow').length < 20);
    console.log('MESURE recherche « pogacar » (saisie -> liste filtrée) :', Date.now() - t2, 'ms ;', await page.$$eval('#co-list .crow .nm', l => l.slice(0, 5).map(x => x.textContent)));
    const t3 = Date.now();
    await page.fill('#co-q', ''); await page.click('[data-cgo*="nat=FRA"]'); await page.waitForFunction(() => location.hash.includes('nat=FRA'));
    await page.waitForTimeout(100);
    console.log('MESURE filtre Français :', Date.now() - t3, 'ms ;', await page.evaluate(() => document.getElementById('co-count').textContent));
    await ctx.close();
  }

  /* ---------- étape 3 : navigation (recherche d'en-tête, retour mobile, sous-navigation, haut de page, raccourci /) ---------- */
  if (!conf.reel) {
    {
      const { ctx, page } = await nouveauContexte(1024, 800);
      const hash = () => page.evaluate(() => location.hash);
      const vis = sel => page.evaluate(s => { const e = document.querySelector(s); return !!e && getComputedStyle(e).display !== 'none' && e.getBoundingClientRect().width > 0; }, sel);
      await visite(page, '#/');
      ok('1024 : champ de recherche d\'en-tête visible, loupe masquée', (await vis('#hsearch')) && !(await vis('#open-search')));
      ok('1024 : bouton retour masqué sur l\'accueil', !(await vis('#back-btn')));
      await page.keyboard.press('/');
      ok('touche / : focus du champ d\'en-tête', await page.evaluate(() => document.activeElement && document.activeElement.id === 'hsearch'));
      await page.keyboard.press('Escape');
      ok('Échap : le champ d\'en-tête perd le focus', await page.evaluate(() => document.activeElement.id !== 'hsearch'));
      await page.click('#hsearch'); await page.keyboard.type('ebau', { delay: 40 });
      await page.waitForSelector('#sr-q'); await page.waitForTimeout(300);
      ok('saisie d\'en-tête -> #recherche/ebau', (await hash()) === '#recherche/ebau', await hash());
      const sr = await page.evaluate(() => ({ v: document.getElementById('sr-q').value, f: document.activeElement.id, c: document.getElementById('sr-q').selectionStart }));
      ok('page recherche : texte repris, focus, curseur à la fin', sr.v === 'ebau' && sr.f === 'sr-q' && sr.c === 4, sr);
      ok('page recherche : champ d\'en-tête masqué (pas de doublon)', !(await vis('#hsearch')));
      await visite(page, '#classements/uci', '#main_PREMIER .pg');
      ok('#to-top absent en haut de page', !(await page.evaluate(() => document.getElementById('to-top').classList.contains('on'))));
      await page.evaluate(() => window.scrollTo(0, 3000)); await page.waitForTimeout(400);
      const h = await page.evaluate(() => document.documentElement.scrollHeight);
      ok('#to-top présent après défilement', await page.evaluate(() => document.getElementById('to-top').classList.contains('on')), h);
      await page.click('#to-top'); await page.waitForFunction(() => window.scrollY === 0, null, { timeout: 8000 }).catch(() => {});
      ok('#to-top : retour en haut', (await page.evaluate(() => Math.round(window.scrollY))) === 0);
      await page.waitForTimeout(300);
      ok('#to-top masqué de nouveau en haut', !(await page.evaluate(() => document.getElementById('to-top').classList.contains('on'))));
      await ctx.close();
    }
    {
      const { ctx, page } = await nouveauContexte(390, 844);
      const hash = () => page.evaluate(() => location.hash);
      const vis = sel => page.evaluate(s => { const e = document.querySelector(s); return !!e && getComputedStyle(e).display !== 'none' && e.getBoundingClientRect().width > 0; }, sel);
      await visite(page, '#/');
      ok('390 : #hsearch masqué, loupe visible', !(await vis('#hsearch')) && (await vis('#open-search')));
      ok('390 : #back-btn masqué sur l\'accueil', !(await vis('#back-btn')));
      await visite(page, '#courses');
      ok('390 : #back-btn masqué sur #courses', !(await vis('#back-btn')));
      await page.goto('about:blank');   // ouverture directe : nouvelle page, aucune navigation préalable
      await visite(page, '#coureur/' + conf.coureur, '#main_PREMIER .art');
      // décision 2A : la fiche est une feuille, fermée par ✕ comme au football (plus de bouton retour d'en-tête)
      ok('390 : fiche en feuille avec ✕', await vis('.cm-croix'));
      const bb = await page.$eval('.cm-croix', e => { const b = e.getBoundingClientRect(); return [Math.round(b.width), Math.round(b.height)]; });
      ok('✕ : zone tactile >= 40 px', bb[0] >= 40 && bb[1] >= 40, bb);
      // ouverture directe : ✕ = page de fond
      await page.click('.cm-croix'); await page.waitForTimeout(500);
      ok('ouverture directe de la fiche -> ✕ = page de fond (#coureurs)', (await hash()).startsWith('#coureurs') && !(await page.$('.cm-fond')), await hash());
      // accueil -> fiche coureur -> ✕ = accueil
      await visite(page, '#/');
      await page.evaluate(id => go('#coureur/' + id), conf.coureur); await page.waitForSelector('#main_PREMIER .art'); await page.waitForTimeout(300);
      await page.click('.cm-croix'); await page.waitForSelector('#main_PREMIER .jpage'); await page.waitForTimeout(300);
      ok('accueil -> fiche -> ✕ = accueil', ['', '#/'].includes(await hash()), await hash());
      // sous-navigation
      await visite(page, '#courses/2026');
      ok('.secnav sur #courses/2026', (await page.$$('#main_PREMIER .secnav')).length === 1 && (await page.$$('#main_PREMIER .secnav [aria-current="page"]')).length === 1);
      const n0 = await page.evaluate(() => history.length);
      await page.click('.secnav-b:has-text("À venir")'); await page.waitForTimeout(500);
      ok('« À venir » : hash remplacé sans nouvelle entrée', (await hash()).startsWith('#courses/2026') && (await hash()).includes('vue=avenir') && (await page.evaluate(() => history.length)) === n0, [await hash(), n0]);
      ok('« À venir » : bouton actif', (await page.$eval('.secnav [aria-current="page"]', e => e.textContent)).startsWith('À venir'));
      await visite(page, '#classements/uci', '#main_PREMIER .pg');
      ok('.secnav sur #classements/uci', (await page.$$('#main_PREMIER .secnav')).length === 1);
      await page.click('.secnav-b:has-text("FDJ")'); await page.waitForTimeout(400);
      ok('classements : FDJ via la sous-navigation', (await hash()) === '#classements/fdj', await hash());
      await visite(page, '#coureurs', '#main_PREMIER .pg');
      ok('.secnav sur #coureurs', (await page.$$('#main_PREMIER .secnav')).length === 1);
      await ctx.close();
    }
    // fiche de course / édition (étape 4b) : bandeau coloré, infobox après le contenu sur mobile, podium 2-1-3, puces, pastilles, crédit unique
    for (const [w, h, suf] of [[390, 844, '390'], [1024, 800, '1024']]) {
      const { ctx, page } = await nouveauContexte(w, h);
      for (const id of ['fx-tour-test', 'fx-a24-tour-hc']) {
        if (id === 'fx-a24-tour-hc') await visite(page, '#courses/2024', '#main_PREMIER .pg');   // l'index 2024 connu : pas de requête 404 vers data/races
        await visite(page, '#course/' + id, '#main_PREMIER .art');
        await page.waitForTimeout(500);
        const b = await page.evaluate(() => {
          const e = document.querySelector('#tete_PREMIER .fe-id.id-course');
          if (!e) return null;
          const T = s => { const x = document.querySelector(s); return x ? x.getBoundingClientRect() : null; };
          const l = T('#table'), sc = T('#stage-chips'), ib = T('#main_PREMIER .infobox'), rm = T('#main_PREMIER .rmain');
          const ibTxt = (document.querySelector('#main_PREMIER .infobox') || {}).textContent || '';
          return { cat: e.closest('.cm-feuille').getAttribute('style') || '', bg: getComputedStyle(e.closest('.cm-feuille-tete')).backgroundImage.slice(0, 20), h1: !!e.querySelector('h1'), nom: e.querySelector('h1').textContent,
            prog: !!e.querySelector('.une-prog'), ibTop: ib && Math.round(ib.top), ibLeft: ib && Math.round(ib.left), rmLeft: rm && Math.round(rm.left), tblTop: l && Math.round(l.top),
            chipsTop: sc && Math.round(sc.top), ibDates: /Dates|Classe UCI|Pays/.test(ibTxt), ibTxt: ibTxt.slice(0, 120) };
        });
        ok(`fiche ${id} ${suf} : bandeau coloré, --cat posé par jeton, h1`, !!b && /--cat:\s*var\(--c-/.test(b.cat) && b.bg.startsWith('linear-gradient') && b.h1, b);
        ok(`fiche ${id} ${suf} : aucun fait du bandeau répété dans l'infobox (Dates / Classe UCI / Pays)`, !!b && !b.ibDates, b && b.ibTxt);
        ok(`fiche ${id} ${suf} : barre de progression seulement pour une course par étapes en cours`, !!b && b.prog === (id === 'fx-tour-test'), b && b.prog);
        if (w === 390) ok(`fiche ${id} 390 : infobox sous la liste des résultats`, !!b && b.ibTop > b.tblTop && (b.chipsTop == null || b.ibTop > b.chipsTop), b);
        else ok(`fiche ${id} 1024 : une colonne, infobox sous les résultats`, !!b && b.ibTop > b.tblTop, b);
      }
      await visite(page, '#course/fx-a24-tour-hc', '#main_PREMIER .art'); await page.waitForTimeout(500);
      const pod = await page.evaluate(() => {
        const c = [...document.querySelectorAll('#podium-slot .pod')];
        const r = c.map(e => ({ rk: e.querySelector('.pk').textContent.trim(), x: Math.round(e.getBoundingClientRect().left), t: Math.round(e.getBoundingClientRect().top), flag: !!e.querySelector('.flag'), lien: !!e.querySelector('a'), mj: !!e.querySelector('.mjs img.mj') }));
        return { n: c.length, ordre: r.slice().sort((a, b) => a.x - b.x).map(x => x.rk).join(''), r1t: (r.find(x => x.rk === '1') || {}).t, autres: Math.min(...r.filter(x => x.rk !== '1').map(x => x.t)), r };
      });
      ok(`fiche archive ${suf} : podium à 3 cartes, 1er au centre (ordre visuel 2-1-3) et plus haut`, pod.n === 3 && pod.ordre === '213' && pod.r1t < pod.autres, pod);
      ok(`fiche archive ${suf} : podium avant le sélecteur d'étapes`, await page.evaluate(() => { const p = document.querySelector('#podium-slot'), c = document.querySelector('#stage-chips'); return !c || p.getBoundingClientRect().top < c.getBoundingClientRect().top; }));
      ok(`fiche archive ${suf} : maillot d'équipe sur le podium (emplacement rempli)`, pod.r.some(x => x.mj), pod.r);
      const pil = await page.evaluate(() => ['1', '2', '3'].map(n => { const e = document.querySelector('#table .rows .row .rk.r' + n); return e ? getComputedStyle(e).backgroundColor !== 'rgba(0, 0, 0, 0)' && getComputedStyle(e).borderRadius !== '0px' : false; }));
      ok(`fiche archive ${suf} : pastilles de rang 1-3 dans la liste`, pil.every(Boolean), pil);
      ok(`fiche archive ${suf} : aucun crédit sur la fiche`, (await page.$$('#fiche-credit, .foot-credits')).length === 0);
      const j = await page.evaluate(() => { const g = document.querySelector('#main_PREMIER .jerseys'); return g ? { cols: getComputedStyle(g).gridTemplateColumns.split(' ').length, img: Math.round(document.querySelector('.jersey .jimg').getBoundingClientRect().height) } : null; });
      ok(`fiche ${suf} : maillots distinctifs en grille ${w === 390 ? 2 : 4} colonnes, image de 48 px`, !!j && j.cols === (w === 390 ? 2 : 4) && j.img >= 46, j);
      await visite(page, '#course/fx-tour-test', '#main_PREMIER .art'); await page.waitForTimeout(500);
      const ch = await page.evaluate(() => {
        const box = document.getElementById('stage-chips'), a = box.querySelector('.stage-chip.active'), fin = box.querySelector('.stage-chip.fin');
        const R = box.getBoundingClientRect(), A = a.getBoundingClientRect();
        return { dansZone: A.left >= R.left - 1 && A.right <= R.right + 1, fin: !fin || [...box.children].pop() === fin, bg: getComputedStyle(a).backgroundColor, date: !!box.querySelector('.stage-chip span'), type: !!box.querySelector('.stage-chip i'), scrollY: Math.round(window.scrollY) };
      });
      ok(`fiche en cours ${suf} : puce active visible dans son conteneur, date et badge de type, page non défilée`, ch.dansZone && ch.date && ch.type && ch.scrollY === 0 && ch.bg !== 'rgba(0, 0, 0, 0)', ch);
      await visite(page, '#course/fx-tour-test/7', '#main_PREMIER .art'); await page.waitForTimeout(400);
      const ch7 = await page.evaluate(() => { const box = document.getElementById('stage-chips'), a = box.querySelector('.stage-chip.active'), R = box.getBoundingClientRect(), A = a.getBoundingClientRect(); return { ok: A.left >= R.left - 1 && A.right <= R.right + 1, sy: Math.round(window.scrollY) }; });
      ok(`fiche étape 7 ${suf} : puce active visible, page non défilée`, ch7.ok && ch7.sy === 0, ch7);
      const eh = await page.evaluate(() => { const e = document.querySelector('#main_PREMIER .stage-head'); return e ? { h2: (e.querySelector('h2') || {}).textContent, vain: !!e.querySelector('.sc-win .nm .rlink'), temps: !!e.querySelector('.sc-tm') } : null; });
      ok(`fiche étape 7 ${suf} : carte d'étape avec vainqueur (nom, temps)`, !!eh && /^Étape 7/.test(eh.h2) && eh.vain && eh.temps, eh);
      await ctx.close();
    }
  }

  /* ---------- étape 4c : fiche coureur (bandeau d'identité, infobox sans doublon, graphique des saisons, palmarès, parcours) ---------- */
  if (!conf.reel) {
    for (const [w, h, suf] of [[390, 844, 'm'], [1024, 800, 'd']]) {
      const { ctx, page } = await nouveauContexte(w, h);
      const T = `coureur ${suf}`;
      await visite(page, '#coureur/' + conf.coureur, '#main_PREMIER .art .tile'); await page.waitForTimeout(500);
      const b = await page.evaluate(() => {
        const ban = document.querySelector('#tete_PREMIER'), ib = document.querySelector('#main_PREMIER .infobox');
        const lib = ib ? [...ib.querySelectorAll('dt')].map(e => e.textContent.trim()) : [];
        const eq = ban && ban.querySelector('.id-eq a, .id-eq');
        const nomEq = ((ban && ban.querySelector('.id-eq a')) || {}).textContent || '';
        const R = e => e ? e.getBoundingClientRect() : null, ph = ban && ban.querySelector('.hero-portrait, .hero-photo');
        const sa = Object.values(state.cr.ent.saisons || {}).filter(x => x.stats && (x.stats.race_days > 0 || x.stats.wins != null || x.stats.podiums != null)).length;
        return { h1: !!(ban && ban.querySelector('h1') && ban.querySelector('h1').textContent.trim()), ph: !!ph, phW: ph && Math.round(R(ph).width), credit: !!(ban && ban.querySelector('.cm-entete .credit a')),
          creditEnBandeau: ban && /Photo/.test((ban.querySelector('.cm-entete .credit') || {}).textContent || ''),
          ibPortrait: ib ? ib.querySelectorAll('.hero-portrait, .hero-photo, .ib-photo, img').length : 0, ibCredPhoto: ib ? /Photo :/.test(ib.textContent) : false,
          lib, nomEq, ibTxt: ib ? ib.textContent : '', nat: ban && /France/.test((ban.querySelector('.art-sub') || {}).textContent || ''),
          eq: !!eq, mj: ban ? ban.querySelectorAll('.id-eq .mjs').length : 0, mjImg: ban ? ban.querySelectorAll('.id-eq .mjs img.mj').length : 0,
          tuileJaune: getComputedStyle(document.querySelector('.kpis .tile.t-jaune') || document.body).borderTopColor, tuileAcc: getComputedStyle(document.querySelectorAll('.kpis .tile')[1]).borderTopColor,
          ibLeft: ib && Math.round(R(ib).left), rmLeft: Math.round(R(document.querySelector('#main_PREMIER .rmain')).left), banTop: ban && Math.round(R(ban).top), ibTop: ib && Math.round(R(ib).top),
          banW: ban && Math.round(R(ban).width), mainW: Math.round(R(document.querySelector('#main_PREMIER .art')).width), sa };
      });
      ok(`${T} : bandeau d'identité avec h1 et portrait (ou initiales)`, b.h1 && b.ph, b);
      ok(`${T} : portrait rond de 64 px dans l'en-tête`, b.phW === 64, b.phW);
      ok(`${T} : crédit photo (auteur / licence liés) dans le bandeau`, b.credit && b.creditEnBandeau, b);
      ok(`${T} : aucun portrait ni crédit photo dans l'infobox`, b.ibPortrait === 0 && !b.ibCredPhoto, b);
      ok(`${T} : nationalité dans le bandeau, absente de l'infobox`, b.nat && !b.lib.some(l => /Nationalit|Pays/.test(l)), b.lib);
      ok(`${T} : équipe dans le bandeau (lien), jamais répétée dans l'infobox`, b.eq && !!b.nomEq && !b.lib.some(l => /quipe/.test(l)) && !b.ibTxt.includes(b.nomEq), b);
      ok(`${T} : emplacement de maillot dans le bandeau`, b.mj === 1, b.mj);
      console.log('INFO ', T, ': maillot du bandeau chargé', b.mjImg);
      ok(`${T} : tuile Victoires à filet --jaune, autres neutres`, b.tuileJaune !== b.tuileAcc, [b.tuileJaune, b.tuileAcc]);
      // feuille de 680 px au plus : une seule colonne, même sur grand écran
      if (w === 1024) ok(`${T} : une seule colonne dans la feuille, infobox sous le bandeau`, Math.abs(b.ibLeft - b.rmLeft) <= 1 && b.ibTop >= b.banTop, b);
      else ok(`${T} : infobox sous le bandeau, une colonne`, b.ibLeft === b.rmLeft && b.ibTop > b.banTop, b);
      // aperçu : graphique des saisons
      const g = await page.evaluate(() => { const s = document.querySelector('#rcontent svg.bars'); return s ? { g: s.querySelectorAll('.bar-g').length, title: !!s.querySelector(':scope > title'), vb: s.getAttribute('viewBox'), w: Math.round(s.getBoundingClientRect().width), h: Math.round(s.getBoundingClientRect().height), v: s.querySelectorAll('.bv').length, an: s.querySelectorAll('.by').length,
        fill: getComputedStyle(s.querySelector('.bv') || s).fill, jaune: getComputedStyle(document.documentElement).getPropertyValue('--jaune').trim(), h2: !!document.querySelector('#rcontent h2.h-sec'), gt: !!document.querySelector('#rcontent .grp-title') } : null; });
      ok(`${T} : graphique des saisons (autant de groupes de barres que de saisons avec données)`, !!g && g.g === b.sa && g.title && g.v >= 1 && g.an >= 1, g);
      ok(`${T} : « Derniers résultats marquants » en h2.h-sec (plus de grp-title)`, !!g && g.h2 && !g.gt, g);
      // palmarès
      await page.click('#rtabs [data-rtab="palmares"]'); await page.waitForTimeout(300);
      const pa = await page.evaluate(() => { const L = [...document.querySelectorAll('#rcontent .res.res, #rcontent button.res')], rk = [1, 2, 3].map(n => { const e = document.querySelector('#rcontent .res .rk.r' + n); return e ? { bg: getComputedStyle(e).backgroundColor, br: getComputedStyle(e).borderRadius } : null; });
        return { n: L.length, cat: L.filter(e => /--cat:\s*var\(--c-/.test(e.getAttribute('style') || '')).length, rk, annees: document.querySelectorAll('#rcontent .grp-d').length, bl: L[0] && getComputedStyle(L[0]).borderLeftWidth }; });
      ok(`${T} : palmarès : pastilles de rang or / argent / bronze rondes (jetons)`, pa.rk.filter(Boolean).length >= 2 && pa.rk.filter(Boolean).every(x => x.bg !== 'rgba(0, 0, 0, 0)' && parseInt(x.br) > 10), pa);
      ok(`${T} : palmarès : filet --cat de catégorie sur les résultats, intertitres d'année`, pa.cat >= 1 && pa.annees >= 1 && pa.bl === '4px', pa);
      // classement UCI
      await page.click('#rtabs [data-rtab="carriere"]'); await page.waitForTimeout(300);
      const sp = await page.evaluate(() => { const s = document.querySelector('#rcontent svg.spark'); return s ? { ar: !!s.querySelector('.ar'), ln: !!s.querySelector('.ln'), last: s.querySelectorAll('.pt.last').length, lab: (s.querySelector('.lastlab') || {}).textContent, fillAr: getComputedStyle(s.querySelector('.ar') || s).fill, ax: !!s.querySelector('.ax') } : null; });
      ok(`${T} : sparkline UCI : aire sous la courbe, point final et son rang en étiquette`, !!sp && sp.ar && sp.ln && sp.last === 1 && /\d/.test(sp.lab || '') && sp.fillAr !== 'rgb(0, 0, 0)', sp);
      if (w === 390) await cap(page, '07e-coureur-uci', '-' + suf);
      // parcours : maillots + crédit unique
      await page.waitForTimeout(300);
      const pc = await page.evaluate(() => ({ lignes: document.querySelectorAll('#rcontent .eqlist li').length, slots: document.querySelectorAll('#rcontent .eqlist .mjs[data-eq]').length, imgs: document.querySelectorAll('#rcontent .eqlist .mjs img.mj').length,
        cred: document.querySelectorAll('#fiche-credit').length }));
      // emplacements : seulement quand le libellé UCI d'une saison de la période est le nom affiché (rien dans le jeu fictif : noms Wikidata différents)
      console.log('INFO ', T, ': parcours, maillots chargés', pc.imgs, '/', pc.slots);
      // jamais le maillot d'une équipe d'un autre nom que celui de la ligne (même slug, via slugEquipe de la page)
      const autreNom = await page.evaluate(() => [...document.querySelectorAll('#rcontent .eqlist li')].filter(li => { const s = li.querySelector('.mjs[data-eq]'), a = li.querySelector('.nm a, .nm');
        return s && slugEquipe(s.dataset.eq) !== slugEquipe((li.querySelector('.nm a') || li.querySelector('.nm')).textContent.trim()); }).map(li => li.textContent.trim()));
      ok(`${T} : parcours : maillot seulement pour le nom affiché sur la ligne`, autreNom.length === 0, autreNom);
      ok(`${T} : aucun crédit hors de « Sources et méthode »`, pc.cred === 0, pc);
      await ctx.close();
    }
    {
      const { ctx, page } = await nouveauContexte(1024, 800);
      await visite(page, '#coureur/demo-antoine-19960828', '#main_PREMIER .art .tile'); await page.waitForTimeout(400);
      const u = await page.evaluate(() => ({ ban: !!document.querySelector('#tete_PREMIER h1'), bars: document.querySelectorAll('#rcontent svg.bars').length, saisons: Object.keys(state.cr.ent.saisons || {}).length,
        ph: !!document.querySelector('#tete_PREMIER .hero-photo, #tete_PREMIER .hero-portrait'), cred: !!document.querySelector('#tete_PREMIER .cm-entete .credit'), solo: document.querySelector('#main_PREMIER .rpage').classList.contains('solo'), aside: !!document.querySelector('#main_PREMIER .rside') }));
      ok('coureur d\'une seule saison : bandeau, pas de graphique des saisons, pas de crédit photo sans photo', u.ban && u.bars === 0 && u.saisons === 1 && u.ph && !u.cred, u);
      ok('infobox vide : pas d\'aside, une colonne centrée (htmlArticle sans infobox)', await page.evaluate(() => { const h = htmlArticle({ head: '', infobox: '', main: 'x' }); return h.includes('rpage solo') && !h.includes('rside'); }) && (u.solo === !u.aside));
      await visite(page, '#coureur/wd-Q99900301', '#main_PREMIER .art .tile'); await page.waitForTimeout(300);
      const wd = await page.evaluate(() => { const ban = document.querySelector('#tete_PREMIER'), ib = document.querySelector('#main_PREMIER .infobox'); return { h1: !!(ban && ban.querySelector('h1').textContent.trim()), ph: !!(ban && ban.querySelector('.hero-photo, .hero-portrait')), ibPh: ib ? ib.querySelectorAll('.hero-portrait, .hero-photo').length : 0, nat: !!(ban && ban.querySelector('.art-sub .flag')) }; });
      ok('fiche légère wd-Q… : bandeau d\'identité (h1, initiales, nationalité), rien dans l\'infobox', wd.h1 && wd.ph && wd.ibPh === 0 && wd.nat, wd);
      await ctx.close();
    }
  }

  /* ---------- fiches : identité dans l'en-tête, onglets directement dessous, nom sur 2 lignes au plus, boutons accessibles ---------- */
  for (const [w, h] of [[360, 780], [390, 844]]) {
    const { ctx, page } = await nouveauContexte(w, h);
    for (const [nom, adr, onglets] of [['coureur', '#coureur/' + conf.coureur, true], ['épreuve', '#epreuve/' + encodeURIComponent(conf.epreuve), true],
      ['équipe', conf.reel ? '#equipe/groupama-fdj-2025' : '#equipe/Q99900110', true], ['course', conf.reel ? '#course/uci-76399' : '#course/fx-a24-tour-hc', false]]) {
      await visite(page, adr, '#main_PREMIER .art'); await page.waitForTimeout(400);
      const x = await page.evaluate(() => {
        const f = [...document.querySelectorAll('.cm-fond')].pop(), tete = f.querySelector('.cm-feuille-tete'), h1 = tete.querySelector('h1'), t = f.querySelector('.fe-page .subtabs.sticky'), c = f.querySelector('.cm-corps');
        return { titres: f.querySelectorAll('h1').length, h1: !!h1 && !!h1.textContent.trim(), lignes: h1 ? Math.round(h1.getBoundingClientRect().height / parseFloat(getComputedStyle(h1).lineHeight)) : 0,
          boutons: [...tete.querySelectorAll('.cm-action')].map(b => Math.round(b.getBoundingClientRect().right)), ecart: t ? Math.round(t.getBoundingClientRect().top - c.getBoundingClientRect().top) : null };
      });
      ok(`fiche ${nom} ${w} : un seul titre, dans l'en-tête, sur 2 lignes au plus, ★ ↻ ✕ à l'écran`, x.titres === 1 && x.h1 && x.lignes <= 2 && x.boutons.length === 3 && x.boutons.every(d => d <= w), x);
      if (onglets) ok(`fiche ${nom} ${w} : onglets directement sous l'en-tête`, x.ecart !== null && Math.abs(x.ecart) <= 1, x);
    }
    await ctx.close();
  }

  /* ---------- favoris reçus du compte : le nom tiré de l'identifiant est remplacé par le vrai dès que la liste est chargée ---------- */
  if (!conf.reel) {
    const { ctx, page } = await nouveauContexte(390, 844);
    await ctx.addInitScript(() => { if (!sessionStorage.fav) { sessionStorage.fav = '1'; localStorage.setItem('velo-favoris-coureurs', JSON.stringify([
      { id: 'epure-paul-19970711', n: 'Epure Paul', f: '' }, { id: 'demo-antoine-19960828', n: 'Nom choisi', f: '' }, { id: 'inconnu-x-19900101', n: 'Inconnu X', f: '' }])); } });
    await visite(page, '#coureurs', '#co-list .crow'); await page.waitForTimeout(300);
    const l = await page.evaluate(() => JSON.parse(localStorage.getItem('velo-favoris-coureurs')));
    const vrai = await page.evaluate(() => state.cIdx.find(c => c.id === 'epure-paul-19970711'));
    ok('favoris : nom et drapeau repris de la liste (identifiant exact)', l[0].n === vrai.n && l[0].n !== 'Epure Paul' && l[0].f === vrai.f, [l[0], vrai.n]);
    ok('favoris : un nom déjà choisi ou un identifiant inconnu ne changent pas', l[1].n === 'Nom choisi' && l[2].n === 'Inconnu X' && l[2].f === '', l);
    await ctx.close();
  }

  /* ---------- fiche ouverte depuis la vue du jour du football (`cm-depuis`) : rien glissé dessous, « retour » ramène d'où l'on vient ---------- */
  if (!conf.reel && conf.socle) {
    const { ctx, page } = await nouveauContexte(390, 844);
    const fiche = url('#course/fx-tour-test/7'), etat = () => page.evaluate(() => ({ n: window.Commun.feuilles.nombre(), depuis: !!(history.state && history.state.depuis), cle: sessionStorage.getItem('cm-depuis') }));
    for (const [nom, cle, attendu] of [['clé égale', fiche, true], ['autre adresse', url('#course/autre'), false]]) {
      await visite(page, '#/classements'); await page.evaluate(u => sessionStorage.setItem('cm-depuis', u), cle);
      await page.goto('about:blank'); await page.goto(url('#/coureurs')); await page.goto('about:blank');
      await page.goto(fiche); await page.waitForSelector('.cm-fond .fe-page .art'); await page.waitForTimeout(400);
      let e = await etat();
      ok(`cm-depuis (${nom}) : clé effacée, ${attendu ? 'aucune page de fond ajoutée' : 'comportement habituel'}`, e.n === 1 && e.cle === null && e.depuis === attendu, e);
      if (attendu) {
        await page.reload(); await page.waitForSelector('.cm-fond .fe-page .art'); await page.waitForTimeout(400);
        e = await etat(); ok('cm-depuis : gardé après rechargement', e.n === 1 && e.depuis, e);
      }
      await page.click('.cm-fond .cm-croix'); await page.waitForTimeout(900);
      const h = page.url();
      ok(`cm-depuis (${nom}) : ✕ ${attendu ? 'revient à la page d\'avant' : 'va à la page de fond'}`, attendu ? h === 'about:blank' : h.includes('#courses'), h);
    }
    await ctx.close();
  }

  /* ---------- pont de l'appli Android (faux Capacitor) : réglages recopiés, lien en attente, liens du foot ; rien hors de l'appli ---------- */
  if (!conf.reel && conf.socle) {
    const { ctx, page } = await nouveauContexte(390, 844);
    await ctx.addInitScript(() => {
      window.appels = [];
      window.Capacitor = { isNativePlatform: () => true, Plugins: {
        Reglages: { enregistrer: a => { window.appels.push(a); return Promise.resolve(); } },
        Notifs: { lienEnAttente: () => { const u = sessionStorage.lienTest; delete sessionStorage.lienTest; return Promise.resolve({ lien: u || null }); } } } };
    });
    await visite(page, '#/classements');
    await page.evaluate(() => { localStorage.setItem('velo-favoris-coureurs', '[]'); localStorage.removeItem('velo-favoris-coureurs'); });
    const a = await page.evaluate(() => window.appels.filter(x => x.cle === 'velo-favoris-coureurs').map(x => x.valeur));
    ok('appli : favori recopié vers Reglages', a.length === 2 && a[0] === '[]' && a[1] === null, a);
    await page.evaluate(() => sessionStorage.setItem('lienTest', 'https://camelbaggy.github.io/coupes-europe/?velo=course/uci-1234/7'));
    await page.reload(); await page.waitForTimeout(1200);
    ok('appli : lien en attente ouvert sur la course', page.url().includes('#course/uci-1234/7'), page.url());
    await page.evaluate(() => window.ouvrirLien('https://camelbaggy.github.io/coupes-europe/?c=ucl'));
    const local = new URL('/coupes-europe/?c=ucl', page.url()).href;
    await page.evaluate(u => window.ouvrirLien(u), local); await page.waitForURL(u => u.pathname === '/coupes-europe/', { timeout: 5000 }).catch(() => {});
    ok('appli : un lien du foot s\'ouvre sur la page du foot', new URL(page.url()).pathname === '/coupes-europe/', page.url());
    await ctx.close();
  }

  /* ---------- actualité des coureurs, transferts, parcours d'une course à venir (données fictives servies à la volée) ---------- */
  if (!conf.reel && conf.socle) {
    const { ctx, page } = await nouveauContexte(390, 844);
    const json = corps => r => r.fulfill({ contentType: 'application/json', body: JSON.stringify(corps) });
    const C = (i, o) => Object.assign({ rider_id: 'fx-' + i, nom: 'Coureur Test' + i, nat: 'FRA', flag: 'fr', equipe: 'Equipe Test', fr: true }, o);
    await ctx.route(/fil_coureurs\.json/, json({ francais: { du: '2026-10-12', au: '2026-10-18', hors_saison: true, coureurs: Array.from({ length: 12 }, (x, i) => C(i, { resultats: [{ date: '2026-10-18', course_id: 'fx-tour-test', course: '100^ Tour * Test', classement: 'stage', etape: 7, rang: 3 }] })) },
      forme: { coureurs: [C(1, { points: 1200, resultats: 4 })] }, saison: { saison: 2026, coureurs: [C(2, { victoires: 9, generaux: 1, podiums: 14 })] } }));
    const mv = (nom, o) => Object.assign({ coureur: { nom, nat: 'FRA', cq_id: 1 }, type: 'transfert', de: { nom: 'Alpha Team', niveau: 'WT' }, vers: { nom: 'Beta Team', niveau: 'Pro' } }, o);
    await ctx.route(/transferts-2027\.json/, json({ saison: 2027, equipes_arretees: ['Gamma Team'], transferts: [mv('BREUILLARD Nicolas'),
      mv('VAN DER POEL Mathieu', { coureur: { nom: 'VAN DER POEL Mathieu', nat: 'NED', cq_id: 2 }, de: { nom: 'Delta Team', niveau: 'Cont' }, vers: { nom: 'Epsilon Team', niveau: 'Cont' } }),
      mv('MARTIN Paul', { coureur: { nom: 'MARTIN Paul', nat: 'FRA', cq_id: 3 }, type: 'retraite', vers: undefined })] }));
    await ctx.route(/parcours\/fx-2027\.json/, json({ course: 'Ronde Fictive', annee: 2027, etapes: [{ date: '2027-05-26', n: 1, de: 'Alpe', vers: 'Bourg', km: 151.5, type: 'En ligne' }] }));
    const avenir = { name: 'Ronde Fictive', country: 'FRA', flag: 'fr', uci_class: '2.2', category: '.2', start_date: '2027-05-26', end_date: '2027-05-26', parcours: 'parcours/fx-2027.json' };
    await ctx.route(/index-2027\.json/, async r => { const j = await (await r.fetch()).json(); j.upcoming = [avenir]; await r.fulfill({ contentType: 'application/json', body: JSON.stringify(j) }); });
    await ctx.route(/jours-2027\.json/, json({ annee: 2027, courses: { 'av-ronde-fictive-2027-05-26': { n: 'Ronde Fictive', cl: '2.2', cat: '.2', av: 1 } },
      jours: { '2027-05-26': [{ r: 'av-ronde-fictive-2027-05-26', st: 'prevu', l: 'Étape 1', de: 'Alpe', vers: 'Bourg', km: 151.5 }] } }));
    const texte = sel => page.$eval(sel, e => e.textContent.replace(/\s+/g, ' ').trim());
    await visite(page, '#coureurs'); await page.waitForSelector('[data-fil="fil-fr"]');
    ok('actualité : titre aux dates réelles, 10 lignes, scories retirées', (await texte('[data-fil="fil-fr"] h2')).includes('12–18 oct.') && await page.$$eval('[data-fil="fil-fr"] .crow', l => l.length) === 10
      && (await texte('[data-fil="fil-fr"] .fil-res')).includes('Tour Test · Étape 7'), await texte('[data-fil="fil-fr"] .fil-res'));
    await page.click('[data-fil="fil-fr"] .more');
    ok('actualité : « Voir plus »', await page.$$eval('[data-fil="fil-fr"] .crow', l => l.length) === 12);
    ok('actualité : trois blocs dans l\'ordre', (await page.$$eval('[data-fil]', l => l.map(e => e.dataset.fil))).join() === 'fil-fr,fil-forme,fil-saison');
    await visite(page, '#equipes?vue=transferts'); await page.waitForSelector('.tr-row');
    const wt = await texte('#tr-liste');
    ok('transferts : WorldTeams par défaut, nom remis dans l\'ordre, retraites à part', wt.includes('Nicolas Breuillard') && !wt.includes('Mathieu') && await page.$$eval('#tr-liste > .crows .tr-row', l => l.length) === 1 && await page.$$eval('#tr-liste .retraites .tr-row', l => l.length) === 1, wt);
    await visite(page, '#equipes?vue=transferts&n=all');
    ok('transferts : toutes les équipes', (await texte('#tr-liste')).includes('Mathieu Van der Poel'), await texte('#tr-liste'));
    await visite(page, '#courses?vue=avenir'); await page.waitForTimeout(500);
    await page.click('a.race-name[href="#avenir/fx-2027"]'); await page.waitForSelector('.cm-fond .fe-page .et-av-l');
    ok('course à venir : fiche avec ses étapes, sans heure', (await texte('.cm-fond .fe-page .et-av-l')).includes('Alpe → Bourg') && !(await texte('.cm-fond .fe-page')).includes('départ'), await texte('.cm-fond .fe-page .et-av-l'));
    await page.click('.cm-fond .cm-croix'); await page.waitForTimeout(700);
    ok('course à venir : ✕ revient au calendrier', page.url().includes('#courses?vue=avenir'), page.url());
    await visite(page, '#/?j=2027-05-26'); await page.waitForSelector('.jc-corps');
    ok('jour : étape à venir avec trajet et lien vers le parcours', (await texte('.jc-corps')).includes('Alpe → Bourg · 151,5 km') && !!(await page.$('.jc-voir[href="#avenir/fx-2027"]')), await texte('.jc-corps'));
    await ctx.close();
  }

  /* ---------- aucun tableau plus large que son cadre, à 360 et 390 px, sur toutes les pages ---------- */
  {
    const EPT = '#epreuve/' + encodeURIComponent(conf.epreuve), C = '#coureur/' + conf.coureur;
    const equipe = conf.reel ? '#equipe/groupama-fdj-2025' : '#equipe/Q99900110';
    const course = conf.reel ? '#course/uci-76399' : '#course/fx-a24-tour-hc';
    const vues = [['#/'], ['#courses'], ['#courses?vue=avenir'], ['#courses/epreuves'], ['#classements/uci'], ['#classements/uci/2024'], ['#classements/fdj'],
      ['#coureurs'], ['#coureurs?vue=francais'], ['#equipes'], ['#recherche/martin'],
      ...['apercu', 'saison', 'palmares', 'stats', 'carriere'].map(o => [C, `#rtabs [data-rtab="${o}"]`]),
      ...['palmares', 'records', 'historique'].map(o => [EPT, `#etabs [data-etab="${o}"]`]),
      ...['effectif', 'mouvements', 'palmares', 'gt', 'historique'].map(o => [equipe, `#qtabs [data-qtab="${o}"]`]),
      ...[['stage'], ['gc'], ['gc', 'points'], ['gc', 'teams'], ['participants'], ['participants', 'pays'], ['participants', 'abandons']].map(l => [course, l.map(o => `#subtabs [data-sub="${o}"]`)])];
    for (const w of [360, 390]) {
      const { ctx, page } = await nouveauContexte(w, 844);
      const trop = [];
      let n = 0;
      for (const [h, onglet] of vues) {
        await visite(page, h); await page.waitForTimeout(250);
        for (const sel of [].concat(onglet || [])) { const b = await page.$(sel); if (b) { await b.click(); await page.waitForTimeout(250); } }
        await page.$$eval('#main_PREMIER details', l => l.forEach(d => { d.open = true; }));
        const r = await page.$$eval('#main_PREMIER .tbl-wrap', l => ({ n: l.length, x: l.filter(e => e.scrollWidth > e.clientWidth + 1).map(e => e.scrollWidth - e.clientWidth) }));
        n += r.n;
        if (r.x.length) trop.push([h, onglet || '', r.x]);
      }
      ok(`${w} px : aucun tableau plus large que son cadre (${n} tableaux vus)`, n > 0 && !trop.length, trop);
      await ctx.close();
    }
  }
  if (!conf.reel) {
    const { ctx, page } = await nouveauContexte(390, 844);
    await visite(page, '#classements/uci');
    ok('classement UCI : « = » réservé aux ex æquo, titre composé par la page', (await page.$$eval('#main_PREMIER .mv', l => l.every(e => e.textContent.trim() !== '='))) && (await page.$eval('#main_PREMIER h2.h-sec', e => e.textContent)).startsWith('Classement UCI'));
    const fr = await page.evaluate(() => [jourMois(1), jourMois(2), dateCourte('2026-05-01'), plage('2026-04-28', '2026-05-01'), statutCourt('DNF'), statutCourt('DNS'), statutCourt('OTL'), nomEquipeAff('Algeria', { nationale: true, pays: 'XXX' })]);
    ok('français : « 1er », Ab. / NP / HD ; sélection sans pays connu : libellé d\'origine', fr.join('|') === '1er|2|1er mai|28 avr. – 1er mai|Ab.|NP|HD|Algeria' || /^1er\|2\|1er mai\|.*1er mai\|Ab\.\|NP\|HD\|Algeria$/.test(fr.join('|')), fr);
    await visite(page, '#courses');
    ok('courses : bloc « Sources et méthode » replié, avec les crédits dus', await page.$eval('#main_PREMIER details.src-page', d => !d.open && ['UCI', 'LNC', 'ASO', 'DirectVélo', 'Wikipédia', 'CC BY-SA', 'Wikidata', 'PCM Mod', 'WorldDB', 'Cyclingnews'].every(t => d.textContent.includes(t))));
    await visite(page, '#courses?vue=avenir');
    const av = await page.evaluate(() => courseAVenir().then(L => [L.length, document.querySelectorAll('#main_PREMIER .cal-item.future').length]));
    ok('« À venir » : toutes les saisons du calendrier', av[0] > 0 && av[1] === av[0], av);
    const avantInconnue = erreurs.length;
    await visite(page, '#course/uci-inconnue', '#main_PREMIER .pg');
    const inc = await page.$eval('#main_PREMIER', e => e.textContent);
    ok('course inconnue : « Course introuvable », sans adresse ni Réessayer', inc.includes('Course introuvable') && !/HTTP|\.json|Réessayer/.test(inc), inc.trim());
    erreurs.length = avantInconnue;   // 404 voulu
    await ctx.close();
    // zones sûres (variable injectée), « À la une », drapeau du vainqueur, ordre de la recherche
    const zs = await nouveauContexte(390, 844);
    await visite(zs.page, '#/');
    const h = await zs.page.evaluate(() => { const r = document.documentElement.style, t = () => Math.round(document.querySelector('header.top').getBoundingClientRect().height); const a = t(); r.setProperty('--safe-area-inset-top', '30px'); r.setProperty('--safe-area-inset-left', '20px'); return [a, t(), parseFloat(getComputedStyle(document.querySelector('main')).paddingLeft)]; });
    ok('zones sûres : en-tête agrandi et contenu décalé', h[1] === h[0] + 30 && h[2] >= 36, h);
    const u = await zs.page.evaluate(() => {
      const L = [{ date: '2026-10-18', race_id: 'x', winner: {} }, { date: '2026-10-18', race_id: 'y', winner: { is_french: true } }, { date: '2026-10-10', race_id: 'z', winner: { is_french: true } }];
      const c = [{ id: 'a', category: '1' }, { id: 'b', category: 'WT' }];
      return [resultatUne(L).race_id, c.sort(ordreUne)[0].id];
    });
    ok('« À la une » : catégorie puis présence française, jamais un résultat ancien', u.join() === 'y,b', u);
    await visite(zs.page, '#courses');
    ok('courses : drapeau accolé à chaque vainqueur, aucune pastille « FR »', await zs.page.$$eval('#main_PREMIER .cal-item b .rlink', l => l.length > 0 && l.every(a => a.closest('.small').querySelector('.flag'))) && (await zs.page.$$eval('#main_PREMIER .badge.fr', l => l.filter(b => b.textContent === 'FR').length)) === 0);
    const tri = await zs.page.evaluate(() => chercher('de').then(L => L.filter(e => e.t === 'c').map(e => [e._n.split(' ').includes('de') ? 0 : 1, e.f === 'fr' ? 0 : 1])));
    ok('recherche : mot exact d\'abord, puis Français', tri.length > 1 && tri.every((x, i) => !i || tri[i - 1][0] < x[0] || (tri[i - 1][0] === x[0] && tri[i - 1][1] <= x[1])), tri.slice(0, 12));
    await zs.ctx.close();
    // panne réseau : jamais mémorisée comme une absence
    const avant = erreurs.length;
    const p2c = await nouveauContexte(390, 844);
    await p2c.page.route('**/ranking.json', r => r.abort());
    await visite(p2c.page, '#classements/uci', '#main_PREMIER .errbox button');
    ok('panne du classement : message et « Réessayer »', true);
    await p2c.page.unroute('**/ranking.json');
    await p2c.page.click('#main_PREMIER .errbox button'); await p2c.page.waitForSelector('#main_PREMIER table, #main_PREMIER .rows .row');
    ok('après le retour du réseau, le classement s\'affiche', true);
    await p2c.page.route('**/jours-*.json', r => r.abort());
    await visite(p2c.page, '#/?j=2026-07-20'); await p2c.page.waitForSelector('#jour .errbox button');
    await p2c.page.unroute('**/jours-*.json');
    await p2c.page.click('#jour .errbox button'); await p2c.page.waitForSelector('#jour .jc');
    ok('panne du calendrier : « Réessayer » puis le jour s\'affiche', true);
    await p2c.ctx.close();
    erreurs.length = avant;   // les erreurs provoquées exprès ne comptent pas
  }

  /* ---------- étape 3 : feuilles, retour, liens, favoris, actualisation, vue par jour ---------- */
  if (!conf.reel && conf.socle) {
    const avantE3 = erreurs.length;
    const toucher = (page, sel, dx, dy) => page.evaluate(([sel, dx, dy]) => {
      const el = document.querySelector(sel), r = el.getBoundingClientRect(), x = r.left + r.width / 2, y = r.top + Math.min(20, r.height / 2);
      const t = (X, Y) => new Touch({ identifier: 1, target: el, clientX: X, clientY: Y });
      const ev = (n, X, Y) => el.dispatchEvent(new TouchEvent(n, { bubbles: true, cancelable: true, touches: n === 'touchend' ? [] : [t(X, Y)], changedTouches: [t(X, Y)] }));
      ev('touchstart', x, y); for (let i = 1; i <= 8; i++) ev('touchmove', x + dx * i / 8, y + dy * i / 8); ev('touchend', x + dx, y + dy);
    }, [sel, dx, dy]);
    const ctx = await browser.newContext({ viewport: { width: 390, height: 844 }, hasTouch: true });
    await servirSocle(ctx);
    await ctx.route('https://flagcdn.com/**', r => r.fulfill({ status: 200, contentType: 'image/svg+xml', body: FLAG_SVG }));
    const page = await ctx.newPage();
    page.on('pageerror', e => erreurs.push(`[pageerror] ${e.message}`));
    const att = () => page.waitForTimeout(700);
    const et = () => page.evaluate(() => ({ h: location.hash, n: window.Commun.feuilles.nombre(), lib: (document.getElementById('jb-lib') || {}).textContent }));
    const aller = async h => { await page.goto('about:blank'); await page.goto(url(h)); await page.waitForSelector('#main .jpage, #main .pg, .fe-page .art'); await att(); };

    // jour de course par étapes, glissement
    await aller('#/?j=2026-07-08');
    const jc = await page.$$eval('#jour .jc', l => l.map(d => d.textContent.replace(/\s+/g, ' ')));
    ok('jour d\'une course par étapes : étape, vainqueur, lien vers la course', jc.length >= 1 && jc.some(t => /Étape \d/.test(t) && /Vainqueur/.test(t) && /Voir la course/.test(t)), jc.map(t => t.slice(0, 90)));
    await toucher(page, '#jour', -160, 0); await att();
    ok('glisser vers la gauche = jour suivant', (await et()).h === '#/?j=2026-07-09', await et());
    await toucher(page, '#jour', 160, 0); await att();
    ok('glisser vers la droite = jour précédent', (await et()).h === '#/?j=2026-07-08', await et());
    const n0 = await page.evaluate(() => history.length);
    await page.click('[data-d="1"]'); await att();
    ok('› change de jour sans entrée d\'historique', (await et()).h === '#/?j=2026-07-09' && (await page.evaluate(() => history.length)) === n0);
    await aller('#/?j=2025-02-30');
    ok('jour impossible dans l\'adresse : aujourd\'hui', (await et()).lib === "Aujourd'hui", await et());

    // lien de notification à froid puis retour ; à chaud ; retour d'Android avec le menu
    await aller('#course/fx-tour-test/7');
    ok('lien à froid : une feuille sur la page de fond', (await et()).n === 1 && !!(await page.$('#main .pg')), await et());
    await page.goBack(); await att();
    ok('retour après un lien à froid : page de fond, pas hors du site', (await et()).n === 0 && (await et()).h.startsWith('#courses'), await et());
    await page.evaluate(() => window.ouvrirLien('#course/fx-tour-test/7')); await att();
    ok('ouvrirLien à chaud : la feuille s\'ouvre', (await et()).n === 1 && (await et()).h === '#course/fx-tour-test/7', await et());
    await page.evaluate(() => state.vue.page.querySelector('[data-rider]').click()); await att();
    ok('feuilles empilées : course puis coureur', (await et()).n === 2, await et());
    await page.goBack(); await att();
    ok('retour : ferme la feuille du dessus seulement', (await et()).n === 1 && (await et()).h.startsWith('#course/'), await et());
    await toucher(page, '.cm-feuille-tete', 0, 500); await page.waitForTimeout(900);
    ok('glisser vers le bas depuis l\'en-tête ferme la fiche', (await et()).n === 0, await et());
    await page.click('#menu-btn'); await att(); await page.goBack(); await att();
    ok('retour avec le menu ouvert : ferme le menu, la page reste', !(await page.evaluate(() => window.Commun.menuOuvert())) && (await et()).h.startsWith('#courses'), await et());

    // étoile et fiche des courses à venir (signalé par le propriétaire le 25/12/2026 : ni l'une ni l'autre)
    await aller('#courses?vue=avenir'); await page.waitForSelector('.cal-item.future');
    const nAv = (await page.$$('.cal-item.future')).length;
    ok('à venir : chaque course a son étoile et sa fiche', nAv > 0 && (await page.$$('.cal-item.future .et-l')).length === nAv && (await page.$$('.cal-item.future .stretch')).length === nAv, nAv);
    await page.click('.cal-item.future .et-l');
    ok('à venir : étoile enregistrée sans ouvrir la fiche', (await page.evaluate(() => JSON.parse(localStorage.getItem('velo-favoris-courses') || '[]').length)) === 1 && page.url().includes('vue=avenir')
      && (await page.$eval('.cal-item.future .et-l', b => b.getAttribute('aria-pressed'))) === 'true');
    ok('à venir : section Favoris en tête de la page', (await page.$$('#main .fav .fav-l')).length === 1
      && await page.evaluate(() => document.querySelector('#main .fav').getBoundingClientRect().top < document.querySelector('.cal-item.future').getBoundingClientRect().top));
    await page.click('.cal-item.future .et-l');
    ok('à venir : étoile retirée', (await page.evaluate(() => JSON.parse(localStorage.getItem('velo-favoris-courses') || '[]').length)) === 0);
    // favoris : ajout, ordre, stockage corrompu
    await aller('#coureur/epure-paul-19970711');
    await page.click('.fe-etoile'); await aller('#coureurs');
    ok('étoile : le coureur est en tête de la page Coureurs', (await page.$$eval('#main .fav-l .nm', l => l.map(a => a.textContent))).join() === 'Paul Épure');
    for (const [nom, v] of [['illisible', '{'], ['objet', '{"a":1}'], ['entrées fausses', '[1,null,{"id":2},{"id":"x"}]']]) {
      await page.evaluate(v => ['velo-favoris-coureurs', 'velo-favoris-equipes', 'velo-favoris-courses'].forEach(k => localStorage.setItem(k, v)), v);
      await aller('#coureurs');
      ok(`favoris corrompus (${nom}) : page entière, aucun favori`, (await page.$$('#main .fav')).length === 0 && (await page.$$('#co-list .crow')).length > 0);
    }

    // actualisation en panne : rien n'est perdu ; puis réussie
    await aller('#course/fx-tour-test/7');
    await page.evaluate(() => { state.vue.F.corps.scrollTop = 250; });
    const lu = () => page.evaluate(() => [state.vue.page.textContent.length, Math.round(state.vue.F.corps.scrollTop)]);
    const l0 = await lu();
    await page.route('**/*.json', r => r.abort());
    await page.click('.fe-actu'); await att();
    ok('panne pendant l\'actualisation : même contenu, même défilement, message', (await lu()).join() === l0.join() && /Actualisation impossible/.test(await page.evaluate(() => document.body.textContent)), [l0, await lu()]);
    await page.unroute('**/*.json');
    await page.route('**/races/fx-tour-test.json', async r => { const rep = await r.fetch(), d = await rep.json(); d.name = 'Tour relu'; await r.fulfill({ json: d }); });
    await page.click('.fe-actu'); await att();
    ok('↻ : données relues, défilement gardé', (await page.evaluate(() => state.vue.F.el.querySelector('h1').textContent)).includes('Tour relu') && Math.abs((await lu())[1] - l0[1]) <= 2, await lu());
    await ctx.close();
    erreurs.length = avantE3;   // pannes provoquées exprès
  }

  await browser.close();
  console.log('ERREURS_CONSOLE', JSON.stringify(erreurs));
  console.log('DEBORDEMENTS', JSON.stringify(debord));
  console.log('ECHECS', JSON.stringify(echecs));
  if (echecs.length || debord.length || erreurs.length) process.exitCode = 2;
})().catch(e => { console.error('ECHEC', e); process.exit(1); });
"""


def serveur(racine):
    class Silencieux(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *a):
            pass
    gestionnaire = functools.partial(Silencieux, directory=str(racine))
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), gestionnaire)   # port 0 = port libre
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("sortie", help="dossier de sortie des captures (obligatoire)")
    ap.add_argument("--data", default="tools/fixtures/data", help="dossier de données relatif à la racine servie (jeu fictif)")
    ap.add_argument("--reel", metavar="DOSSIER", help="données réelles : dossier servi (index.html, data, archives) ; captures préfixées vrai-")
    ap.add_argument("--socle", help="dossier commun/v1 du dépôt coupes-europe (défaut : ../coupes-europe/commun/v1 s'il existe)")
    ap.add_argument("--archives", default="archives", help="valeur de ?archives= en mode --reel")
    args = ap.parse_args()
    sortie = Path(args.sortie)
    sortie.mkdir(parents=True, exist_ok=True)
    racine = Path(args.reel) if args.reel else RACINE
    srv = serveur(racine)
    port = srv.server_address[1]
    print(f"[INFO] serveur local sur 127.0.0.1:{port} ({racine}), captures dans {sortie}")
    chromium = None
    for p in sorted(Path("/opt/pw-browsers").glob("chromium-*/chrome-linux*/chrome")):
        chromium = str(p)
    socle = Path(args.socle) if args.socle else RACINE.parent / "coupes-europe" / "commun" / "v1"
    conf = {"socle": str(socle.resolve()) if (socle / "commun.js").is_file() else "", "port": port, "data": args.data, "sortie": str(sortie), "chromium": chromium, "reel": bool(args.reel),
            "archives": args.archives if args.reel else "", "prefixe": "vrai-" if args.reel else "",
            "epreuve": "tour de france|FRA" if args.reel else "grand prix de test sur mer fictif|FRA",
            "coureur": "pogacar-tadej-19980921" if args.reel else "epure-paul-19970711",
            "coureur2": "merlier-tim-19921030" if args.reel else ""}
    env = dict(os.environ, NODE_PATH=NODE_PATH, APERCU_CONF=json.dumps(conf))
    with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as f:
        f.write(SCRIPT_NODE.replace("#main_PREMIER", PREMIER).replace("#tete_PREMIER", TETE))
        script = f.name
    try:
        r = subprocess.run(["node", script], env=env, capture_output=True, text=True, timeout=900)
    finally:
        os.unlink(script)
    print(r.stdout)
    if r.returncode:
        print(r.stderr, file=sys.stderr)
    srv.shutdown()
    sys.exit(r.returncode)


if __name__ == "__main__":
    main()
