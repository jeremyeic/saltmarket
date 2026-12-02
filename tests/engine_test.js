// Headless rules-engine tests. Run with: python3 tests/run_engine.py  (concatenates ENGINE+PROTO and runs macOS jsc)
var console = {log: function(){ print(Array.prototype.join.call(arguments,' ')); }};
var fails = 0;
function ok(c, m){ if(!c){ fails++; if(fails<40) console.log('FAIL: '+m); } }
let seed = 12345; function rr(){ seed = (seed*1103515245+12345) & 0x7fffffff; return seed/0x7fffffff; }
function pick(list){
  // favour progress so random games finish: swaps are many, so weight them down
  const w = list.map(a => a.t==='swap'?0.04 : a.t==='sell'?3 : a.t==='take'?2 : 1.5);
  let s = w.reduce((a,b)=>a+b,0), x = rr()*s;
  for(let i=0;i<list.length;i++){ x-=w[i]; if(x<=0) return list[i]; } return list[list.length-1];
}
const GIDS = 'abcdefghijklmnopqrstuvwxyz0123456789';
const stats = {A:0,B:0,moves:0,maxMoves:0,undos:0,rounds:0,deck:0,tokens:0,draws:0,swaps:0,maxLegal:0,ties:0};
const N = 500;
const TOTAL = E.GOODS.reduce((a,g)=>a+g.cards,0) + E.NSKIFF;
for(let g=0; g<N; g++){
  let gid=''; for(let i=0;i<5;i++) gid+=GIDS[Math.floor(rr()*36)];
  const G = {gid, moves:[]};
  let st = [P.fresh(G)], S = st[0], guard = 0;
  while(S.phase==='play' && guard++<3000){
    if(G.moves.length && rr()<0.03 && st.length>1){ G.moves.push('u'); st=P.step(st,'u'); S=st[st.length-1]; stats.undos++; continue; }
    const L = E.legal(S); ok(L.length>0, 'no legal moves '+gid+' at '+G.moves.length);
    if(!L.length) break;
    stats.maxLegal = Math.max(stats.maxLegal, L.length);
    const a = pick(L), code = P.encode(a), back = P.decode(code);
    const norm = x => JSON.stringify(x.t==='swap'?{t:x.t,m:x.m,g:x.g.slice().sort()}:x);
    ok(norm(back)===norm(a), 'roundtrip '+JSON.stringify(a)+' -> '+code+' -> '+JSON.stringify(back));
    ok(code.length<=7 && code[0]!=='u', 'code length/prefix '+code);
    ok(E.why(S,a)===null, 'legal move rejected: '+E.why(S,a)+' '+JSON.stringify(a));
    if(a.t==='swap') stats.swaps++;
    const r0 = S.round;
    try { st = P.step(st, code); } catch(e){ ok(false, 'legal move threw: '+e.message+' '+JSON.stringify(a)+' game '+gid+' #'+G.moves.length); break; }
    G.moves.push(code); S = st[st.length-1];
    // invariants (within a round: every card is somewhere)
    if(S.round===r0 && S.phase==='play'){
      const inHands = ['A','B'].reduce((n,w)=>n+S[w].hand.reduce((a,b)=>a+b,0)+S[w].sk,0);
      const inMarket = S.market.filter(c=>c!=null).length;
      ok(inHands+inMarket+S.deck.length+S.disc===TOTAL, 'card count '+(inHands+inMarket+S.deck.length+S.disc)+' game '+gid+' #'+G.moves.length);
      ok(inMarket===5, 'market not full while playing '+gid);
      ['A','B'].forEach(w=>{ ok(E.handN(S[w])<=7, 'hand over 7 '+gid); ok(S[w].sk>=0 && S[w].hand.every(n=>n>=0), 'negative count '+gid); });
      const toks = E.GOODS.map((gd,i)=>gd.tok.length - S.tok[i].length), held = ['A','B'].reduce((n,w)=>n+S[w].tok.length,0);
      ok(toks.reduce((a,b)=>a+b,0)===held, 'token conservation '+gid);
      ok(S.tok.filter(x=>!x.length).length<3, 'round should have ended (tokens) '+gid);
    }
    if(S.round!==r0){ stats.rounds++; const r=S.rounds[S.rounds.length-1]; stats[r.why]++; if(r.tie==='draw') stats.draws++; else if(r.tie) stats.ties++;
      ok(r.A.total===r.A.goods+r.A.bonus+(r.fleet==='A'?5:0) && r.B.total===r.B.goods+r.B.bonus+(r.fleet==='B'?5:0), 'round totals');
      ok(!r.winner || r.A.total!==r.B.total || r.tie, 'winner without tie flag');
      if(r.winner && !r.tie) ok(r[r.winner].total > r[E.opp(r.winner)].total, 'winner has fewer coins');
      if(S.phase==='play') ok(S.cur===(r.winner?E.opp(r.winner):S.cur), 'loser should open next round');
    }
  }
  ok(S.phase==='over', 'game did not finish '+gid+' after '+G.moves.length+' moves');
  if(S.winner){ stats[S.winner.who]++; ok(S.pen[S.winner.who]===2, 'winner needs 2 pennants'); }
  stats.moves += G.moves.length; stats.maxMoves = Math.max(stats.maxMoves, G.moves.length);
  const R = P.replay(G), S2 = R[R.length-1];
  ok(P.stateHash(S2)===P.stateHash(S) && P.check(S2)===P.check(S), 'replay mismatch '+gid);
  const mid = Math.floor(G.moves.length/2); let st3 = P.replay(G, mid); for(let i=mid;i<G.moves.length;i++) st3=P.step(st3,G.moves[i]);
  ok(P.stateHash(st3[st3.length-1])===P.stateHash(S), 'incremental mismatch '+gid);
}
// message round-trips
const G = {gid:'k3x9q', hostSeat:'B', names:{A:'Alice',B:'Bobby'}, moves:['c','t3','xv66666','x3' + '45','s5a','u']};
ok(P.parse(P.msgN(G)).name==='Bobby' && P.parse(P.msgN(G)).hostSeat==='B', 'N');
ok(P.parse(P.msgJ(G)).name==='Alice', 'J');
G.moves.forEach((c,i)=>{ const m=P.msgM(G,i,'z'); ok(m.length<=16, 'M too long '+m); const p=P.parse(m); ok(p.code===c && p.i===i && p.chk==='z', 'M parse '+m); });
ok(P.parse(P.msgX(G,'A')).seat==='A' && P.parse(P.msgY(G,'B')).seat==='B', 'XY');
ok(P.parse(P.msgA(G,'A','abcd1234')).id==='abcd1234' && P.parse(P.msgA(G,'B',null)).id===null, 'A');
const r=P.parse(P.msgR(G)); ok(r && r.n===6 && r.nonce.length===3, 'R');
['t5','x1','x36','s00','s0b','q','c1','xw66'].forEach(c=>{ let threw=false; try{ P.decode(c); }catch(e){ threw=true; } ok(threw, 'bad code accepted '+c); });
// specific rules on a hand-built state
(function(){
  let S=E.newGame({gid:'rules'});
  S.cur='A'; S.market=[6,6,0,1,3]; S.A.hand=[1,0,0,2,0,0]; S.A.sk=2; S.B.hand=[0,0,0,0,0,0];
  ok(E.why(S,{t:'sell',g:0,n:1})!==null, 'pearls need 2');
  ok(E.why(S,{t:'sell',g:3,n:1})===null, 'tea single ok');
  ok(E.why(S,{t:'take',i:0})!==null, 'cannot take one skiff');
  ok(E.why(S,{t:'swap',m:0b01100,g:[6,6]})===null, 'swap 2 goods for 2 skiffs');
  ok(E.why(S,{t:'swap',m:0b10100,g:[3,6]})!==null, 'cannot give back tea while taking tea');
  ok(E.why(S,{t:'swap',m:0b00011,g:[6,6]})!==null, 'cannot swap for skiffs');
  ok(E.why(S,{t:'swap',m:0b00100,g:[6]})!==null, 'swap needs 2');
  let T=E.apply(S,{t:'skiffs'}); ok(T.A.sk===4 && T.market.filter(c=>c===6).length<=3 && T.cur==='B', 'take skiffs');
  T=E.apply(S,{t:'swap',m:0b01100,g:[6,6]}); ok(T.A.sk===0 && T.A.hand[0]===2 && T.A.hand[1]===1 && T.market[2]===6 && T.market[3]===6, 'swap result');
  const S2=E.clone(S); S2.A.hand=[0,0,0,0,0,5]; S2.tok[5]=[1,1]; S2.bon[5]=[9];
  T=E.apply(S2,{t:'sell',g:5,n:5}); ok(T.A.tok.length===2 && T.A.bon[0]===9 && T.A.hand[5]===0, 'sell with short pile + chest');
  const S3=E.clone(S); S3.A.hand=[2,2,1,1,1,0]; ok(E.why(S3,{t:'take',i:2})!==null, 'hand limit');
  ok(E.why(S3,{t:'swap',m:0b01100,g:[6,6]})!==null, 'swap over hand limit');
  ok(E.why(S3,{t:'swap',m:0b01100,g:[3,4]})===null, 'swap within hand limit');
  // round end by tokens: empty 2 piles, then sell the last of a third
  const S4=E.clone(S); S4.tok[0]=[]; S4.tok[1]=[]; S4.tok[3]=[1]; S4.A.hand=[0,0,0,1,0,0]; S4.A.tok=[7,7,6]; S4.B.tok=[5]; S4.A.sk=1; S4.B.sk=3;
  T=E.apply(S4,{t:'sell',g:3,n:1}); const rr2=T.rounds[T.rounds.length-1];
  ok(rr2 && rr2.why==='tokens' && rr2.fleet==='B' && rr2.A.total===21 && rr2.B.total===10 && rr2.winner==='A' && T.pen.A===1 && T.round===2 && T.cur==='B', 'round end by tokens '+JSON.stringify(rr2));
  // round end by deck
  const S5=E.clone(S); S5.deck=[]; T=E.apply(S5,{t:'take',i:4}); ok(T.rounds.length===1 && T.rounds[0].why==='deck', 'round end by deck');
  // tie-breaks
  const S6=E.clone(S); S6.deck=[]; S6.A.tok=[5]; S6.A.bon=[]; S6.B.tok=[3]; S6.B.bon=[2]; S6.A.sk=S6.B.sk=0; S6.A.hand=[0,0,0,0,0,0];
  T=E.apply(S6,{t:'take',i:4}); ok(T.rounds[0].winner==='B' && T.rounds[0].tie==='chests', 'tie on chests');
  // match end
  const S7=E.clone(S6); S7.pen={A:0,B:1}; T=E.apply(S7,{t:'take',i:4}); ok(T.phase==='over' && T.winner.who==='B', 'match over');
})();
console.log(JSON.stringify(stats));
console.log(fails? 'ENGINE TESTS FAILED ('+fails+')' : 'ENGINE TESTS PASSED');
