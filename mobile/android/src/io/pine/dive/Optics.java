package io.pine.dive;

import android.app.AlertDialog;
import android.content.Intent;
import android.net.Uri;
import android.provider.Settings;
import android.widget.*;
import java.text.Normalizer;
import java.util.regex.Pattern;
import org.json.*;
import static io.pine.dive.Main.*;

final class Optics {
    static final Pattern BLOCK=Pattern.compile("验证码|口令|付款|支付|转账|删除|密码|下单|购买|发消息|发送|授权|登录|提交|确认|身份证|银行卡|私信|指纹|解锁|收款码|改密|人脸|密钥|pay|delete|send|submit|purchase|password|login|sign.?in|sign.?up|transfer|passcode|pin code|verify|allow|install|confirm",Pattern.CASE_INSENSITIVE);
    static boolean sensitive(String text){
        if(text==null||text.matches("(?s).*[\\p{Cc}\\p{Cf}].*"))return true;
        String plain=Normalizer.normalize(text,Normalizer.Form.NFKC).replaceAll("\\s+","");
        return BLOCK.matcher(plain).find()||plain.matches(".*\\d{7,}.*")||plain.toLowerCase(java.util.Locale.ROOT).contains("pincode");
    }
    static void offer(Main m,String goal){
        if(m.optics!=null){m.announce("看屏指路已开启，请切到目标页面");return;}
        long revision=m.revision;
        boolean can=Settings.canDrawOverlays(m);
        LinearLayout wrap=m.stack(false);m.pad(wrap,22,10);
        m.put(wrap,m.label("切到目标应用，避开私人信息。只有在松果上确认发送，面壁模型才会收到当前这张照片、目标和最近两次提示的控件名。",15,INK,false),3);
        CheckBox marker=new CheckBox(m);
        marker.setText("这一次也在手机屏幕上圈出来");
        marker.setChecked(false);marker.setTextColor(INK);
        if(can)m.put(wrap,marker,11);
        String note=can?"开启后，手机显示四角标记。松果定位成功后，可点「手机圈出」。提示只标位置，不代点。":
                "默认在松果上看提示。允许「显示在其他应用上层」后，才能选手机圈点。随时可在系统撤销。";
        m.put(wrap,m.label(note,13,DIM,false),8);
        AlertDialog.Builder panel=new AlertDialog.Builder(m).setTitle("让松果带你找下一步").setView(wrap)
                .setNegativeButton("取消",null)
                .setPositiveButton("发给松果",(d,w)->{
                    if(!m.paired||m.dead||!m.front||m.revision!=revision||!goal.equals(m.request.getText().toString().trim())){
                        m.error("任务有变化，请重新核对");return;
                    }
                    Optics.begin(m,goal,can&&marker.isChecked()&&Settings.canDrawOverlays(m));
                });
        if(!can)panel.setNeutralButton("设置手机圈点",(d,w)->{
            try{
                m.startActivity(new Intent(Settings.ACTION_MANAGE_OVERLAY_PERMISSION,Uri.parse("package:"+m.getPackageName())));
                m.announce("在列表找到松手并允许悬浮显示。回来点「看屏指路」，勾选本次手机圈点。");
            }catch(RuntimeException e){m.error("系统不支持此入口，可以在松果看提示");}
        });
        panel.show();
    }
    static void localOffer(Main m){
        if(m.dead||!m.front||m.acting||!m.paired||m.optics!=null)return;
        long revision=m.revision;
        boolean can=Settings.canDrawOverlays(m);
        new AlertDialog.Builder(m).setTitle("面对面指路")
                .setMessage("把手机竖放在松果镜头前。对方在松果的小屏上点位置，你的手机就能亮一个提示圈。"
                    +"\n\n只在本地处理，不访问模型。屏幕内容会出现在松果上，请避开私人信息。圈点不产生点击，按 Fn 随时停止。"
                    +(can?"":"\n\n请先允许「显示在其他应用上层」，返回后再点一次面对面指路。"))
                .setNegativeButton("取消",null)
                .setPositiveButton(can?"开始本地指路":"前往设置",(d,w)->{
                    if(m.dead||!m.front||!m.paired||m.acting||m.optics!=null||m.revision!=revision)return;
                    if(!can){
                        try{m.startActivity(new Intent(Settings.ACTION_MANAGE_OVERLAY_PERMISSION,Uri.parse("package:"+m.getPackageName())));}
                        catch(RuntimeException e){m.error("请从系统设置中查找悬浮显示权限");}
                    }else if(Settings.canDrawOverlays(m)){
                        m.edit("");begin(m,"",true,true);
                    }else m.error("无法显示提示圈，请检查悬浮显示权限");
                }).show();
    }
    static void begin(Main m,String goal,boolean optical){
        begin(m,goal,optical,false);
    }
    private static void begin(Main m,String goal,boolean optical,boolean local){
        if(m.optics!=null)m.optics.close();
        m.goal=goal;m.openPanel();m.plan=null;m.topic=null;m.shot=null;
        if(local)m.request.setHint("本次只在本地指点");
        m.wantPointer=optical;m.optics=new Optics(m,local);
        m.status("screen","等待你切换应用");m.tag.setText(local?"面对面指路":"看屏指路");
        LinearLayout card=m.stack(false);m.pad(card,16,16);card.setBackground(m.box(PAPER,20));m.put(m.preview,card,0);
        m.put(card,m.label(local?"本地指路已开启":optical?"镜头定位已开启":"看松果屏幕上的提示",20,INK,true),0);
        m.put(card,m.label(local?"先打开想学习的页面。四角出现标记后，让对方用松果定格画面，再点一下需要提示的位置。":optical?"切到目标应用，保持竖屏。四角出现标记后，用松果拍下完整屏幕，再核对矫正后的照片。":"切到你想操作的应用。松果上点「找下一步」，用镜头对准屏幕后核对照片。",15,DIM,false),10);
        if(optical)m.put(card,m.label("在松果点「手机圈出」，保持页面不变。圆圈会短暂出现在手机上，由你决定点哪里。",14,DIM,false),9);
        m.beat=m.label("等待取景",15,INK,true);m.put(card,m.beat,17);
        m.put(card,m.label((local?"照片仅在松果处理。":"每张图单独确认。")+"3 分钟后结束，按松果 Fn 可提前停止。",12,DIM,false),8);
        Optics current=m.optics;
        m.put(card,m.action("切回上一个应用",PAPER,INK,()->{
            if(!m.front||m.dead||!m.paired||m.optics!=current)return;
            try{if(m.isTaskRoot()&&m.moveTaskToBack(false))return;}catch(RuntimeException ignored){}
            m.announce("请从最近任务里切换应用，保持手机竖屏。");
        }),13);
        m.put(m.preview,m.action("结束指路",INK,PALE,()->m.stop("已结束指路")),10);
        m.ui.postDelayed(m.optics.timeout,180000);
    }
    final Main owner;
    final boolean localOnly;
    Pointer pointer;
    long stepNumber,lastSequence;
    String label="";
    final Runnable timeout=this::expire;
    final Runnable draw=this::show;
    Optics(Main m,boolean local){owner=m;localOnly=local;}
    void expire(){if(owner.optics==this)owner.stop("指路已超时，请重新发起");}
    void show(){
        if(owner.optics!=this||!owner.wantPointer||owner.front)return;
        pointer=new Pointer(owner);
        if(!pointer.show())pointer=null;
    }
    void departed(){
        if(owner.wantPointer){
            owner.revision++;lastSequence=0;
            owner.ui.removeCallbacks(draw);owner.ui.postDelayed(draw,320);
        }
    }
    void returned(){
        owner.ui.removeCallbacks(draw);
        if(owner.wantPointer)owner.revision++;
        if(pointer!=null){pointer.close();pointer=null;}
    }
    void report(JSONObject out)throws JSONException{
        out.put("optical",owner.wantPointer).put("localOnly",localOnly);
        if(pointer!=null){
            JSONObject geometry=pointer.geometry();
            if(geometry!=null)out.put("frame",geometry);
        }
    }
    boolean receive(JSONObject cmd){
        if("mark".equals(cmd.optString("op"))){
            if(pointer==null||owner.front||!(cmd.opt("x") instanceof Integer)||!(cmd.opt("y") instanceof Integer))return false;
            long seq=cmd.optLong("seq",-1);
            if(seq<=0||seq!=lastSequence||label.isEmpty())return false;
            String badge=localOnly?"松果指点":label;
            return pointer.point(cmd.optInt("x",-1),cmd.optInt("y",-1),seq,stepNumber,badge);
        }
        int step=cmd.optInt("n",-1);long seq=cmd.optLong("seq",-1);
        String target=cmd.optString("label",""),cue=cmd.optString("cue","");
        if(seq<=lastSequence||step<0||step>50||target.length()>12||sensitive(target))return false;
        if(localOnly&&!"manual".equals(cue))return false;
        String feedback;
        switch(cue){
            case "manual":
                if(!owner.wantPointer||owner.front||pointer==null||!target.isEmpty()||step<1||pointer.geometry()==null)return false;
                target="手动指点";feedback="第 "+step+" 步    松果上手动指出的位置";break;
            case "point":
                if(target.isEmpty()||step<1)return false;
                feedback="第 "+step+" 步    找「"+target+"」";break;
            case "wrong":feedback="可能走到了别的页面，请核对后返回";target="";break;
            case "done":feedback="可能已经到了，按你的需要自行选择";target="";break;
            case "retry":feedback="没看清，请把手机画面拍完整";target="";break;
            case "hold":feedback="画面好像没变，这张没有发送";target="";break;
            default:return false;
        }
        stepNumber=step;label=target;lastSequence=seq;
        if(owner.beat!=null)owner.beat.setText(feedback);
        return true;
    }
    void close(){
        if(localOnly)owner.request.setHint("比如，帮我把字调大");
        owner.ui.removeCallbacks(timeout);owner.ui.removeCallbacks(draw);
        if(pointer!=null){pointer.close();pointer=null;}
    }
}
