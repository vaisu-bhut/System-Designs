// Hands out the rows of emails.csv one at a time, in order, each exactly once.
const fs = require('fs');
const path = require('path');
const lines = fs.readFileSync(path.join(__dirname, 'emails.csv'), 'utf8').split('\n').filter(l => l.length > 0).slice(1);
let next = 0;
module.exports = {
  nextEmail: function (context, events, done) {
    const row = next < lines.length ? lines[next++].split(',') : ['-1', '', '', '', '', '', '', ''];
    ['seq', 'message_id', 'to', 'sender', 'subject', 'body', 'date', 'received_at'].forEach((k, i) => { context.vars[k] = row[i]; });
    return done();
  }
};
