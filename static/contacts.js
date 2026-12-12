'use strict';
(() => {
  // 仓库内置的是示例联系方式；线上由 CUSTOMER_CONTACTS 环境变量注入真实值。
  const fallback = [
    {id:'wechat',label:'微信客服',value:'example_wechat',url:'https://weixin.qq.com/'},
    {id:'qq-group',label:'QQ群',value:'123456789',url:'mqqapi://card/show_pslcard?src_type=internal&version=1&uin=123456789&card_type=group&source=qrcode'},
    {id:'qq-person',label:'个人 QQ',value:'987654321',url:'https://wpa.qq.com/msgrd?v=3&uin=987654321&site=qq&menu=yes'},
    {id:'telegram',label:'Telegram 客服',value:'@ExampleSupport',url:'https://t.me/ExampleSupport'},
    {id:'channel',label:'Telegram 频道',value:'@ExampleChannel',url:'https://t.me/ExampleChannel'},
    {id:'whatsapp',label:'WhatsApp',value:'+1 555 010 0000',url:'https://wa.me/15550100000'}
  ];
  const node = document.getElementById('customer-contacts');
  let contacts = fallback;
  if (node) {
    try {
      const parsed = JSON.parse(node.textContent);
      if (Array.isArray(parsed) && parsed.length) contacts = parsed;
    } catch (error) {
      contacts = fallback;
    }
  }
  window.CustomerContacts = contacts;
})();
