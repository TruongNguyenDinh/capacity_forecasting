import nodemailer from 'nodemailer';

export function createMailer(env=process.env) {
  const ready=!!(env.SMTP_HOST && env.SMTP_PORT && env.SMTP_USER && env.SMTP_PASS && env.APP_BASE_URL);
  const transport=ready ? nodemailer.createTransport({
    host:env.SMTP_HOST,
    port:Number(env.SMTP_PORT),
    secure:Number(env.SMTP_PORT)===465,
    auth:{user:env.SMTP_USER,pass:env.SMTP_PASS},
  }) : null;
  return {
    ready,
    async sendReset({to,username,resetUrl,expiresMinutes}) {
      if(!transport) throw new Error('Email delivery is not configured');
      await transport.sendMail({
        from:env.SMTP_FROM || env.SMTP_USER,
        to,
        subject:'Đặt lại mật khẩu Wind Farm Forecast',
        text:`Xin chào ${username},\n\nYêu cầu đặt lại mật khẩu đã được ADMIN duyệt. Mở liên kết này để tự đặt mật khẩu mới (chỉ dùng được một lần, hết hạn sau ${expiresMinutes} phút):\n${resetUrl}\n\nNếu bạn không gửi yêu cầu này, hãy bỏ qua email.`,
        html:`<p>Xin chào ${escapeHtml(username)},</p><p>Yêu cầu đặt lại mật khẩu đã được ADMIN duyệt.</p><p><a href="${escapeHtml(resetUrl)}">Đặt mật khẩu mới</a></p><p>Liên kết chỉ dùng một lần và hết hạn sau ${expiresMinutes} phút. Nếu bạn không yêu cầu, hãy bỏ qua email này.</p>`,
      });
    },
  };
}

function escapeHtml(value) {
  return String(value).replace(/[&<>"']/g,char=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[char]));
}
