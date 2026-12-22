/**
 * 个人账本：把 Gmail 里的购物收据和订单邮件推送给账本，用来核对每笔买了什么、按商品拆分类别。
 * 可以在多个 Google 账号里各装一份，推送到同一个账本。
 *
 * 只读：脚本只搜索和读取邮件，不发送、不删除、不加标签、不修改任何邮件。
 * 每封邮件只推送一次（已推送的邮件 ID 记在本脚本的属性里）。
 *
 * 推荐用法：在账本网站的「收据推送」里点「生成脚本」，复制那份已经填好地址和令牌的脚本。
 * 手动用法：把下面两行的占位符换掉，或者在「项目设置 → 脚本属性」里填 API_URL 和 TOKEN（脚本属性优先）。
 */
var API_URL = '__API_URL__';
var TOKEN = '__TOKEN__';

// 要找的购物收据：Gmail 自动识别的“购物/收据”邮件，加上标题像收据、订单确认、发票的邮件，
// 再加上几个常用商家。排除推广邮件。可以按需要增减。
var QUERY = 'newer_than:45d -category:promotions (' +
  'label:^smartlabel_receipt ' +
  'OR subject:(receipt OR invoice OR "order confirmation" OR "your order" OR "order #" OR "payment received" ' +
  'OR "thanks for your order" OR "thank you for your order" OR 收据 OR 订单 OR 发票) ' +
  'OR from:auto-confirm@amazon.com OR from:shipment-tracking@amazon.com OR from:order-update@amazon.com ' +
  'OR from:sayweee.com OR from:wholefoodsmarket.com OR subject:"Whole Foods")';
var MAX_PER_RUN = 8;        // 每次最多推送几封（每封要等模型解析十几秒）
var KEEP_IDS = 300;         // 脚本属性单个值上限约 9KB；忘掉的旧邮件再推时账本会识别为重复，不再解析         // 记住最近推送过的多少封

function pushOrderEmails() {
  var props = PropertiesService.getScriptProperties();
  var url = props.getProperty('API_URL') || API_URL;
  var token = props.getProperty('TOKEN') || TOKEN;
  if (!url || !token || url.indexOf('__') === 0 || token.indexOf('__') === 0) {
    throw new Error('请用账本网站「收据推送」里生成的脚本，或在脚本属性里填 API_URL 和 TOKEN');
  }
  var done = JSON.parse(props.getProperty('DONE_IDS') || '[]');
  var seen = {};
  done.forEach(function (id) { seen[id] = true; });

  var sent = 0;
  // 一页 50 个会话，最多翻 10 页；已推送的跳过，所以较早的收据也会陆续轮到
  for (var start = 0; start < 500 && sent < MAX_PER_RUN; start += 50) {
  var threads = GmailApp.search(QUERY, start, 50);
  if (!threads.length) break;
  for (var t = 0; t < threads.length && sent < MAX_PER_RUN; t++) {
    var messages = threads[t].getMessages();
    for (var m = 0; m < messages.length && sent < MAX_PER_RUN; m++) {
      var msg = messages[m];
      // 多个 Google 账号都装这个脚本时，用账号的哈希作前缀，避免不同邮箱的邮件 ID 撞车（不发送邮箱地址本身）
      var id = accountTag() + ':' + msg.getId();
      if (seen[id]) continue;
      var text = msg.getPlainBody() || stripHtml(msg.getBody());
      if (!text.trim()) { done.push(id); seen[id] = true; continue; }   // 没有正文（纯图片）解析不出订单，不推送
      var res = UrlFetchApp.fetch(url, {
        method: 'post',
        contentType: 'application/json',
        headers: { Authorization: 'Bearer ' + token },
        payload: JSON.stringify({
          messageId: id,
          from: msg.getFrom(),
          subject: msg.getSubject(),
          date: msg.getDate().toISOString(),
          text: text.slice(0, 12000)
        }),
        muteHttpExceptions: true
      });
      var code = res.getResponseCode();
      if (code === 401) throw new Error('账本拒绝了令牌：令牌可能已重新生成或停用，请到账本网站「收据推送」重新生成脚本');
      if (code >= 200 && code < 300) {
        done.push(id);
        seen[id] = true;
        var dup = false;
        try { dup = JSON.parse(res.getContentText()).duplicate === true; } catch (e) {}
        if (!dup) sent++;   // 账本已有的邮件不占本次名额
      }
      else if (code >= 400 && code < 500 && code !== 429) { done.push(id); seen[id] = true; }   // 这封邮件本身不被接受，重推也没用
      // 429（今天额度用完）和 5xx（账本暂时不可用）不记为已推送，下次再试
    }
  }
  }
  props.setProperty('DONE_IDS', JSON.stringify(done.slice(-KEEP_IDS)));
  Logger.log('本次推送 ' + sent + ' 封');
}

var ACCOUNT_TAG = null;
function accountTag() {
  if (ACCOUNT_TAG) return ACCOUNT_TAG;
  var email = Session.getEffectiveUser().getEmail() || 'unknown';
  var digest = Utilities.computeDigest(Utilities.DigestAlgorithm.SHA_256, email);
  ACCOUNT_TAG = digest.slice(0, 4).map(function (b) { return ('0' + (b & 0xff).toString(16)).slice(-2); }).join('');
  return ACCOUNT_TAG;
}

function stripHtml(html) {
  return (html || '').replace(/<style[\s\S]*?<\/style>/gi, ' ').replace(/<[^>]+>/g, ' ')
    .replace(/&nbsp;/g, ' ').replace(/&amp;/g, '&').replace(/\s+/g, ' ');
}

/** 运行一次即可：建立每小时自动运行的触发器。 */
function install() {
  ScriptApp.getProjectTriggers().forEach(function (tr) {
    if (tr.getHandlerFunction() === 'pushOrderEmails') ScriptApp.deleteTrigger(tr);
  });
  ScriptApp.newTrigger('pushOrderEmails').timeBased().everyHours(1).create();
  pushOrderEmails();
}
