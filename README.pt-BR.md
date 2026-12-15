# anchorscreen: uma tela de alarme de âncora para o Signal K

*[English version](README.md)*

> **Em desenvolvimento.** Ainda não há nada para instalar. O repositório está sendo montado; a
> primeira versão utilizável vai aparecer no [changelog](CHANGELOG.md).

Vigia de fundeio para um Raspberry Pi com **Signal K / OpenPlotter**: uma página para soltar a
âncora, ajustar o raio de giro e acompanhar a trilha do barco, e um **alarme sonoro tocado pelo
próprio Pi** num alto-falante pequeno com amplificador, que funciona sem internet e sem celular.

Feito a bordo do veleiro *Sailing Utopia* (Skysail 39). Projeto irmão do
**[windscreen](https://github.com/modafocabr/windscreen)**, a tela de vento. Os dois são
independentes: cada um instala e roda sozinho. Quando os dois estão no mesmo Pi, eles dividem a
telinha DSI (planejado, ver abaixo).

## Planejado

- **A vigilância é feita pelo [signalk-anchoralarm-plugin](https://github.com/sbender9/signalk-anchoralarm-plugin)**
  (Scott Bender). O anchorscreen não refaz o cálculo: lê os valores `navigation.anchor.*` e a
  notificação `notifications.navigation.anchor` do plugin, e manda os comandos pela API REST dele
  (soltar, ajustar raio, levantar). Ver o
  [`src/index.ts`](https://github.com/sbender9/signalk-anchoralarm-plugin/blob/master/src/index.ts)
  do plugin.
- **Som a bordo**: toca em loop enquanto a notificação da âncora estiver em estado de alarme e o
  `method` tiver `"sound"`; para quando volta a `normal` ou é silenciada.
- **Mapa sem internet**: âncora, raio de giro, posição e trilha do barco desenhados na própria
  página, sem tiles de mapa.
- **Kiosk na telinha DSI**, no mesmo esquema do windscreen. Dividida com o windscreen quando os
  dois estão ativos: vento na metade esquerda, âncora na direita; um alarme traz a âncora para a
  tela cheia.
- Só biblioteca padrão do Python e uma página HTML única, como o windscreen. Interface em pt-BR.

## Licença

[MIT](LICENSE)
