/**
* @license
*
* Copyright IBM Corp. 2019, 2026
*
* This source code is licensed under the Apache-2.0 license found in the
* LICENSE file in the root directory of this source tree.
*
* Also refer to the following links for third-party dependencies:
* https://www.npmjs.com/package/@floating-ui/core
* https://www.npmjs.com/package/@floating-ui/dom
* https://www.npmjs.com/package/@floating-ui/utils
* https://www.npmjs.com/package/@ibm/telemetry-js
* https://www.npmjs.com/package/@lit/context
* https://www.npmjs.com/package/@lit/reactive-element
* https://www.npmjs.com/package/lit
* https://www.npmjs.com/package/lit-element
* https://www.npmjs.com/package/lit-html
* https://www.npmjs.com/package/lodash-es
* https://www.npmjs.com/package/tslib
*/
import{t as e}from"./class-map-BeTJLAA0.js";import{t}from"./if-defined--UZXjaqa.js";import{s as n,t as r}from"./decorate-W3i5Af1P.js";import{n as i,t as a}from"./button-DmNgyQGY.js";import{t as o}from"./carbon-element-DgPTymXo.js";let s=class extends a{_handleClickLinkSkeleton(e){this.disabled&&(e.preventDefault(),e.stopPropagation())}render(){let{autofocus:r,disabled:i,download:a,href:o,hreflang:s,ping:c,rel:l,size:u,target:d,type:f}=this,p=e({"cds--btn":!0,"cds--skeleton":!0,[`cds--btn--${u}`]:!!u,[`cds--layout--size-${u}`]:!!u});return o?n`
          <a
            id="button"
            role="button"
            class="${p}"
            download="${t(a)}"
            href="${t(o)}"
            hreflang="${t(s)}"
            ping="${t(c)}"
            rel="${t(l)}"
            target="${t(d)}"
            type="${t(f)}"
            @click="${this._handleClickLinkSkeleton}"></a>
        `:n`
          <button
            id="button"
            class="${p}"
            ?autofocus="${r}"
            ?disabled="${i}"
            type="${t(f)}"></button>
        `}static{this.styles=i}};s=r([o(`cds-button-skeleton`)],s);