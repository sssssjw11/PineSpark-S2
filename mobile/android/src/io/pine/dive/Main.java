package io.pine.dive;

import android.app.*;
import android.os.*;
import android.content.*;
import android.content.pm.PackageManager;
import android.graphics.*;
import android.graphics.drawable.*;
import android.net.Uri;
import android.provider.*;
import android.speech.RecognizerIntent;
import android.text.*;
import android.view.*;
import android.widget.*;
import org.json.JSONObject;
import java.util.*;
import java.util.concurrent.*;
import java.util.concurrent.atomic.AtomicReference;

public final class Main extends Activity {
    static final int INK=0xff183832,BG=0xfff5f5ed,PAPER=0xffffffff,PALE=0xffe5eddf,
            DIM=0xff526a61,ORANGE=0xffffaa74,LIME=0xffd5f5a8,BRICK=0xff933e26;
    final Handler ui=new Handler(Looper.getMainLooper());
    final Map<Character,TextView> keys=new LinkedHashMap<>();
    LinearLayout body,panel,preview,actions,home;
    boolean routing,remoteOffer,remoteRoute,quickAsk;
    CheckBox boardPermit;
    long turnCode;
    int routeStep;
    Journey.Topic topic;
    Journey.Advice routeAdvice;
    boolean wantPointer;
    Optics optics;
    TextView tag,board,tip,mode1,mode2,output,caption,beat,halt,progress;
    EditText request;
    ScrollView scroll;
    Plan plan,undoPlan;
    Shot shot;
    Finder finder;
    LensCheck lens;
    String phase="idle",detail="准备就绪",expr="",goal="";
    boolean guide=true,front,dead,external,paired,programEdit,acting;
    int epoch,index;
    long revision,voiceRevision=-1;
    Link link;
    AlertDialog pairing;
    ImageView codeView;
    TextView connectNote;
    int dp(int n){return Math.round(getResources().getDisplayMetrics().density*n);}
    boolean snug(){
        android.content.res.Configuration c=getResources().getConfiguration();
        return c.screenWidthDp<356||c.fontScale>1.18f;
    }
    LinearLayout stack(boolean horizontal){
        LinearLayout v=new LinearLayout(this);
        v.setOrientation(horizontal?LinearLayout.HORIZONTAL:LinearLayout.VERTICAL);
        if(horizontal)v.setGravity(Gravity.CENTER_VERTICAL);
        return v;
    }
    void pad(View v,int x,int y){v.setPadding(dp(x),dp(y),dp(x),dp(y));}
    GradientDrawable box(int color,int radius){
        GradientDrawable b=new GradientDrawable();b.setColor(color);b.setCornerRadius(dp(radius));return b;
    }
    void fill(View v,int color,int r){
        v.setBackground(new RippleDrawable(android.content.res.ColorStateList.valueOf(0x18183732),box(color,r),null));
    }
    TextView label(String s,float sz,int color,boolean bold){
        TextView v=new TextView(this);v.setText(s);v.setTextSize(sz);v.setTextColor(color);
        if(bold)v.setTypeface(Typeface.DEFAULT_BOLD);
        v.setGravity(Gravity.CENTER_VERTICAL);v.setIncludeFontPadding(false);v.setLineSpacing(dp(2),1);return v;
    }
    TextView action(String s,int fg,int bg,Runnable func){
        TextView v=label(s,14,fg,true);v.setGravity(Gravity.CENTER);v.setMinHeight(dp(46));
        v.setMinWidth(dp(46));pad(v,snug()?6:12,11);
        fill(v,bg,15);v.setOnClickListener(a->func.run());v.setFocusable(true);
        v.setAccessibilityDelegate(new View.AccessibilityDelegate(){
            @Override public void onInitializeAccessibilityNodeInfo(View view,android.view.accessibility.AccessibilityNodeInfo info){
                super.onInitializeAccessibilityNodeInfo(view,info);info.setClassName("android.widget.Button");
            }});
        return v;
    }
    void put(LinearLayout root,View v,int gap){
        LinearLayout.LayoutParams lp=new LinearLayout.LayoutParams(-1,-2);lp.topMargin=dp(gap);root.addView(v,lp);
    }
    void cell(LinearLayout row,View v,boolean flex,int gap){
        LinearLayout.LayoutParams lp=new LinearLayout.LayoutParams(flex?0:-2,-2,flex?1:0);
        lp.leftMargin=dp(gap);row.addView(v,lp);
    }
    void announce(String s){
        tip.setText(s);tip.setTextColor(DIM);tip.setVisibility(View.VISIBLE);
    }
    void error(String s){announce(s);tip.setTextColor(BRICK);Toast.makeText(this,s,Toast.LENGTH_SHORT).show();}
    void clearFinder(){
        if(finder!=null){finder.close();finder=null;}
    }
    void status(String state,String msg){
        if(!"review".equals(state)&&!"editing".equals(state))undoPlan=null;
        if(lens!=null&&!"calibrate".equals(state)){lens.close();lens=null;}
        if(!"review".equals(state)&&!"understand".equals(state))clearFinder();
        if("stopped".equals(state)||"idle".equals(state))shot=null;
        if(!"screen".equals(state)){
            if(!"understand".equals(state))goal="";
            if(optics!=null){optics.close();optics=null;}
            wantPointer=false;
        }
        phase=state;detail=msg;revision++;
        if(beat!=null)beat.setText(msg);
    }
    @Override public void onCreate(Bundle b){
        super.onCreate(b);
        quickAsk=AskTile.take(getIntent());
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_SECURE);
        scroll=new ScrollView(this);scroll.setBackgroundColor(BG);scroll.setFillViewport(true);
        scroll.setOnApplyWindowInsetsListener((v,in)->{
            if(Build.VERSION.SDK_INT>=35)v.setPadding(in.getSystemWindowInsetLeft(),in.getSystemWindowInsetTop(),in.getSystemWindowInsetRight(),in.getSystemWindowInsetBottom());
            return in;
        });
        body=stack(false);pad(body,18,15);scroll.addView(body,new ScrollView.LayoutParams(-1,-2));
        setContentView(scroll);
        LinearLayout head=stack(true);put(body,head,0);
        ImageView icon=new ImageView(this);icon.setImageResource(R.drawable.mark);
        head.addView(icon,new LinearLayout.LayoutParams(dp(34),dp(34)));
        cell(head,label(snug()?"松手":"松手   PineDive",17,INK,true),true,9);
        board=action("连接松果",INK,PALE,this::pair);cell(head,board,false,6);
        panel=stack(false);panel.setBackground(box(INK,25));pad(panel,17,14);put(body,panel,13);
        LinearLayout meta=stack(true);put(panel,meta,0);
        tag=label("想让手机做什么？",15,LIME,true);cell(meta,tag,true,0);
        cell(meta,label("✦",17,ORANGE,true),false,0);
        request=new EditText(this);request.setBackground(null);request.setTextColor(PAPER);
        request.setHintTextColor(0xffb9cfc0);request.setHint("比如，帮我把字调大");request.setTextSize(21);
        request.setMaxLines(3);request.setMinLines(2);request.setGravity(Gravity.START|Gravity.CENTER_VERTICAL);
        request.setInputType(android.text.InputType.TYPE_CLASS_TEXT|android.text.InputType.TYPE_TEXT_FLAG_MULTI_LINE);
        request.setFilters(new InputFilter[]{new InputFilter.LengthFilter(180)});
        request.setImportantForAutofill(View.IMPORTANT_FOR_AUTOFILL_NO);request.setPadding(0,dp(5),0,dp(5));put(panel,request,5);
        request.addTextChangedListener(new TextWatcher(){
            public void beforeTextChanged(CharSequence s,int st,int before,int count){}
            public void onTextChanged(CharSequence s,int st,int before,int count){
                if(programEdit)return;
                if(acting)stop("指令已变更，原任务停止");
                if(preview!=null&&home!=null)closePanel();
                if(s.toString().trim().isEmpty()){plan=null;status("idle","准备就绪");}
                else status("editing","正在编辑");
            }
            public void afterTextChanged(Editable a){}
        });
        LinearLayout inputBar=stack(true);put(panel,inputBar,9);
        cell(inputBar,action("说话",PAPER,0xff30554b,this::voice),false,0);
        cell(inputBar,action("看屏指路",PAPER,0xff30554b,this::screen),true,7);
        cell(inputBar,action("下一步",INK,LIME,this::previewRequest),true,7);
        tip=label("",13,DIM,false);tip.setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_POLITE);put(body,tip,10);
        preview=stack(false);put(body,preview,9);preview.setVisibility(View.GONE);
        Home.build(this);
        body.setFocusableInTouchMode(true);body.requestFocus();tip.setVisibility(View.GONE);
    }

    void closePanel(){
        preview.setVisibility(View.GONE);preview.removeAllViews();beat=null;keys.clear();
        tag.setText("想让手机做什么？");home.setVisibility(View.VISIBLE);
        tip.setVisibility(View.GONE);
    }
    void openPanel(){
        clearEditor();home.setVisibility(View.GONE);
        preview.setVisibility(View.VISIBLE);preview.removeAllViews();beat=null;keys.clear();
        tip.setVisibility(View.GONE);
        scroll.post(()->scroll.smoothScrollTo(0,0));
    }
    void clearEditor(){
        request.clearFocus();
        ((android.view.inputmethod.InputMethodManager)getSystemService(INPUT_METHOD_SERVICE)).hideSoftInputFromWindow(request.getWindowToken(),0);
    }
    void drawRoute(Journey.Topic chosen){
        clearFinder();undoPlan=null;
        shot=null;plan=null;topic=chosen;openPanel();tag.setText("设置指路");
        LinearLayout sheet=stack(false);pad(sheet,16,15);sheet.setBackground(box(PAPER,22));put(preview,sheet,0);
        LinearLayout row=stack(true);put(sheet,row,0);
        cell(row,label(chosen.title,22,INK,true),true,0);
        cell(row,action("收起",DIM,PAPER,()->{stop("已收起");closePanel();}),false,4);
        String middle=chosen==Journey.Topic.FONT||chosen==Journey.Topic.SCALE?"找文字或显示大小入口":"找「"+chosen.title+"」";
        String[] steps={"打开系统的显示设置",middle,chosen.choice};
        for(int i=0;i<steps.length;i++){
            LinearLayout line=stack(true);
            TextView number=label(String.valueOf(i+1),13,INK,true);number.setGravity(Gravity.CENTER);
            number.setBackground(box(i==2?0xffffe0cd:PALE,13));
            line.addView(number,new LinearLayout.LayoutParams(dp(27),dp(27)));
            cell(line,label(steps[i],15,INK,i==2),true,10);put(sheet,line,10);
        }
        beat=label("",13,DIM,false);put(sheet,beat,13);
        status("review","在手机上跟着提示点，最终选项由你决定。");
        boardPermit=null;
        if(paired){
            CheckBox remote=boardPermit=new CheckBox(this);remote.setText("本次允许在松果上点「帮我点」");
            remote.setTextSize(14);remote.setTextColor(INK);remote.setMinHeight(dp(46));remote.setChecked(false);
            remote.setOnCheckedChangeListener((b,on)->remoteOffer=on);
            put(sheet,remote,5);
        }
        remoteOffer=false;
        put(sheet,action("开始设置指路",PAPER,INK,()->launchRoute(chosen,true)),12);
        put(sheet,action("仅打开显示设置",INK,BG,()->launchRoute(chosen,false)),8);
        put(preview,action("用松果镜头看屏指路",INK,PALE,this::screen),9);
    }
    void launchRoute(Journey.Topic selection,boolean assist){
        if(acting||topic!=selection||!front)return;
        Wayfinder service=Wayfinder.active;
        if(assist&&service==null){
            new AlertDialog.Builder(this).setTitle("开启可选的设置指路")
                .setMessage("需要在系统无障碍设置中启用「松手 · 设置指路」，再回这里点开始。它只在你发起任务后查找显示相关的菜单，不上传页面或截图。只有你点「帮我点」时才会代点一个菜单入口。不会操作开关和滑杆。")
                .setPositiveButton("前往设置",(d,w)->{
                    try{startActivity(new Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS));}
                    catch(RuntimeException ex){error("请从手机设置里找到无障碍服务");}
                }).setNegativeButton("暂不开启",null).show();
            return;
        }
        Intent settings=new Intent(Settings.ACTION_DISPLAY_SETTINGS);
        try{
            if(assist){
                settings.setPackage(SettingsPage.PACKAGE);
                acting=external=routing=true;remoteRoute=remoteOffer&&paired;
                remoteOffer=false;
                if(boardPermit!=null)boardPermit.setChecked(false);
                turnCode=0;routeAdvice=null;routeStep=1;
                status("route","等待显示设置打开");
                service.start(this,selection);
            }
            startActivity(settings);
            if(!assist)status("handoff","已交给系统，请自己选择");
        }catch(RuntimeException ex){
            if(assist&&service!=null&&service.has(this))service.finish("此系统不支持设置指路",false);
            error("无法打开显示设置，可以试试松果看屏指路");
        }
    }
    void routeUpdate(Journey.Advice a,long serial){
        if(dead||!routing)return;
        routeAdvice=a;turnCode=serial;routeStep=a.step;
        status("route",a.text);
    }
    void routeEnd(String msg,boolean ok){
        if(dead)return;
        acting=external=routing=remoteRoute=false;routeAdvice=null;
        epoch++;status(ok?"done":"stopped",msg);
        Toast.makeText(this,msg,Toast.LENGTH_SHORT).show();
    }
    JSONObject report(JSONObject out)throws Exception{
        if(lens!=null&&"calibrate".equals(phase))lens.report(out);
        if("screen".equals(phase)&&optics!=null)optics.report(out);
        if("capture".equals(phase)&&shot!=null)out.put("media",shot.type.code).put("people",shot.count);
        if(!routing||topic==null)return out;
        Journey.Advice shown=routeAdvice;
        return out.put("topic",topic.name()).put("routeStep",routeStep)
                .put("cue",shown==null?"WAIT":shown.mode.name())
                .put("target",shown==null||shown.target==null?"":shown.target.label)
                .put("serial",turnCode)
                .put("mayPress",remoteRoute&&shown!=null&&shown.mode==Journey.Mode.READY);
    }
    void screen(){
        if(acting){stop("手机已接管");return;}
        if(!paired){pair();return;}
        String s=request.getText().toString().trim();
        if(s.isEmpty()||s.length()>96){error("先输入要找的功能，最多 96 字");return;}
        if(Optics.sensitive(s)){
            error("敏感步骤请自己操作");return;
        }
        Optics.offer(this,s);
    }
    void help(){
        new AlertDialog.Builder(this).setTitle("松手使用说明")
          .setMessage("说「屏幕老是自己黑」找休眠设置，「268 元三人分」试分账，「明天下午两点开会」建日程草稿。可以接着说「提前半小时」「改回去」。手机的语音服务负责听写。"
            +"\n\n计算可选只指路或逐键代按。系统计算器和设置指路各自使用可选的无障碍服务。设置中只代点经你确认的菜单，开关和最终选项由你决定。"
            +"\n\n配对后，松果可看见任务状态、当前按键或菜单名。拍小票、包装、海报时，只有在松果上确认才发送单张照片给面壁模型。找设置时也可单独同意发送一句话。"
            +"\n\n看屏指路会把目标交给松果，确认照片后再发给模型。面对面指路直接在松果画面上点位置，全程本地。手机圈点需要悬浮显示权限，只提示位置。两种模式都请避开私人信息，按松果 Fn 可停止。")
          .setPositiveButton("知道了",null).show();
    }
    void edit(String s){
        if(acting||"screen".equals(phase)||"understand".equals(phase))stop("已更换任务");
        programEdit=true;
        try{request.setText(s);request.setSelection(request.length());}
        finally{programEdit=false;}
    }
    void voice(){
        if(dead||!front||voiceRevision>=0)return;
        if(acting||lens!=null||"screen".equals(phase)||"understand".equals(phase))stop("语音接管，原任务已停止");
        Intent i=new Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH)
            .putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL,RecognizerIntent.LANGUAGE_MODEL_FREE_FORM)
            .putExtra(RecognizerIntent.EXTRA_LANGUAGE,"zh-CN")
            .putExtra(RecognizerIntent.EXTRA_PROMPT,"例如，屏幕老是自己黑");
        voiceRevision=revision;
        try{startActivityForResult(i,41);}catch(Exception e){
            voiceRevision=-1;error("本机没有可用语音服务，可以用输入法或文字");
        }
    }
    @Override protected void onActivityResult(int rc,int result,Intent data){
        super.onActivityResult(rc,result,data);
        if(rc!=41)return;
        long requested=voiceRevision;
        voiceRevision=-1;
        // A recognition activity can outlive Fn, a disconnect or a newer draft.
        if(dead||requested!=revision||result!=RESULT_OK||data==null)return;
        ArrayList<String> a=data.getStringArrayListExtra(RecognizerIntent.EXTRA_RESULTS);
        if(a==null||a.isEmpty()||a.get(0)==null||a.get(0).trim().isEmpty())return;
        if(a.get(0).length()>180){error("这句话太长，请分开说");return;}
        if(a.get(0).trim().matches("(?:请|帮我)?(?:停止|停下|取消|算了|结束|别按了)(?:这个|本次|当前|这次)?(?:操作|任务|指路|代按|一下)?[。！!]?")){stop("已取消");return;}
        if(a.get(0).trim().matches("(?:帮我)?(?:改回去|撤销这次修改|改回原来)[。！!]?")&&undoPlan!=null){undoDraft();return;}
        String spoken=a.get(0);edit(spoken);closePanel();status("editing","正在核对语音");
        previewRequest();
    }
    void previewRequest(){
        String raw=request.getText().toString();
        if("review".equals(phase)&&undoPlan!=null&&plan!=null&&
                (raw.equals(plan.raw())||raw.equals("计时 "+plan.value)))return;
        if(acting)stop("已停止原任务");
        if(raw.trim().matches("^(?:请|帮我)?(?:开启|打开|开始)?(?:面对面指路|本地指点|手动指点)[。！!]?$")){
            if(!paired){announce("连接后点「面对面指路」，只在本地处理。");pair();}
            else Optics.localOffer(this);
            return;
        }
        Journey.Topic chosen=Journey.guess(raw);
        if(chosen!=null){drawRoute(chosen);return;}
        try{
            Shot capture=Shot.guess(raw,shot);
            if(capture!=null){capture.draw(this);return;}
            Plan next=Plan.parse(raw,plan);
            boolean change=raw.trim().matches("^(?:请)?(?:帮我)?(?:改成|改为|换成|改到|换到|挪到|调整到|提前|推迟|晚|早|延后|延长|缩短|增加|减少|后推|往后挪|再?(?:加|减|乘|除|多|少)).*");
            acceptDraft(next,change);
            scroll.post(()->scroll.smoothScrollTo(0,dp(25)));
        }catch(IllegalArgumentException e){
            if(Finder.suitable(raw.trim())){Finder.offer(this,raw.trim());return;}
            closePanel();status("idle","请核对指令");
            error(e instanceof NumberFormatException?"数字格式有误，请用阿拉伯数字":e.getMessage());
        }
    }
    void acceptDraft(Plan next,boolean correction){
        Plan previous=plan;
        undoPlan=correction&&previous!=null&&previous.kind==next.kind?previous:null;
        plan=next;
        if(undoPlan!=null)edit(next.kind==Plan.Kind.TIMER?"计时 "+next.value:next.raw());
        showPreview();
    }
    void undoDraft(){
        if(undoPlan==null||acting||!"review".equals(phase))return;
        plan=undoPlan;undoPlan=null;
        edit(plan.raw());showPreview();
        announce("已恢复上一次草稿");
    }
    void correctionBar(LinearLayout sheet){
        if(undoPlan==null)return;
        String summary=undoPlan.value;
        LinearLayout previous=stack(true);
        cell(previous,label("原来  "+summary,13,DIM,false),true,0);
        cell(previous,action("改回去",INK,PALE,this::undoDraft),false,6);
        put(sheet,previous,8);
    }
    void changePeople(int delta){
        if(acting||plan==null||!plan.isShare()||!"review".equals(phase))return;
        int people=plan.share().people+delta;
        if(people<1||people>100){error("人数范围是 1 到 100");return;}
        acceptDraft(Plan.parse("改成"+people+"个人",plan),true);
    }
    void splitPanel(LinearLayout sheet){
        Plan.Share split=plan.share();
        LinearLayout line=stack(true);put(sheet,line,6);
        if(snug()||split.total().length()>8){
            line.addView(label("分账人数",14,DIM,true),new LinearLayout.LayoutParams(0,-2,1));
        }else cell(line,label(split.total()+" 元",24,INK,true),true,0);
        TextView less=action("−",INK,PALE,()->changePeople(-1));
        TextView more=action("+",INK,PALE,()->changePeople(1));
        less.setContentDescription("减少一人");more.setContentDescription("增加一人");
        less.setMinWidth(dp(42));more.setMinWidth(dp(42));
        less.setEnabled(split.people>1);more.setEnabled(split.people<100);
        if(!less.isEnabled())less.setAlpha(.5f);
        if(!more.isEnabled())more.setAlpha(.5f);
        cell(line,less,false,3);cell(line,label(split.people+" 人",15,INK,true),false,9);cell(line,more,false,9);
        LinearLayout receipt=stack(false);pad(receipt,12,11);receipt.setBackground(box(0xffedf5e3,16));put(sheet,receipt,10);
        if(snug()||split.total().length()>8)put(receipt,label("合计 "+split.total()+" 元",15,DIM,true),0);
        put(receipt,label(snug()?split.note().replace("，","\n"):split.note(),16,INK,true),snug()?5:0);
        put(receipt,label("算式  "+plan.value+(split.extra>0?"   ·   已分配尾差":"   ·   刚好平分"),12,DIM,false),5);
    }
    void showPreview(){
        clearFinder();
        topic=null;shot=null;openPanel();
        LinearLayout sheet=stack(false);pad(sheet,15,15);sheet.setBackground(box(PAPER,21));put(preview,sheet,0);
        boolean math=plan.kind==Plan.Kind.CALC;
        LinearLayout line=stack(true);put(sheet,line,0);
        cell(line,label(math?"计算器  /  "+plan.title:"核对后交给系统",13,DIM,true),true,0);
        cell(line,action("收起",DIM,PAPER,()->{stop("已收起");closePanel();}),false,2);
        if(plan.isShare())splitPanel(sheet);
        else put(sheet,label(plan.value,25,INK,true),3);
        correctionBar(sheet);
        if(math){
            if(!plan.isShare())put(sheet,label("先核对算式，再选择操作方式",12,DIM,false),5);
            LinearLayout options=stack(true);put(sheet,options,13);
            mode1=action("只指路",INK,PALE,()->selectMode(true));
            mode2=action("逐键代按",INK,PALE,()->selectMode(false));
            cell(options,mode1,true,0);cell(options,mode2,true,7);selectMode(guide);
            put(sheet,action("用内置算板",PAPER,INK,()->startPad()),12);
            put(sheet,action("用系统计算器  ↗",INK,BG,this::systemCalculator),7);
        }else{
            put(sheet,label(plan.title,16,DIM,false),6);
            if(plan.kind==Plan.Kind.EVENT)put(sheet,label("按手机时区，默认一小时。在日历中手动保存。",12,DIM,false),9);
            put(sheet,action(plan.kind==Plan.Kind.TIMER?"确认并打开时钟":plan.kind==Plan.Kind.EVENT?"打开日程草稿":"确认打开",PAPER,INK,this::handoff),14);
        }
        beat=label("",13,DIM,false);put(preview,beat,9);status("review","等待你确认");tag.setText("动作预览");
    }
    void selectMode(boolean g){
        guide=g;
        for(TextView b:new TextView[]{mode1,mode2}){
            boolean sel=(b==mode1)==g;
            fill(b,sel?LIME:BG,14);b.setSelected(sel);b.setText((sel?"✓  ":"")+(b==mode1?"只指路":"逐键代按"));
        }
    }
    void handoff(){
        if(plan==null||acting)return;
        Intent i;
        switch(plan.kind){
            case MAP:i=new Intent(Intent.ACTION_VIEW,Uri.parse("geo:0,0?q="+Uri.encode(plan.value)));break;
            case TIMER:i=new Intent(AlarmClock.ACTION_SET_TIMER).putExtra(AlarmClock.EXTRA_LENGTH,(int)plan.amount)
                     .putExtra(AlarmClock.EXTRA_MESSAGE,"松手计时").putExtra(AlarmClock.EXTRA_SKIP_UI,false);break;
            case EVENT:i=new Intent(Intent.ACTION_INSERT,CalendarContract.Events.CONTENT_URI)
                    .putExtra(CalendarContract.EXTRA_EVENT_BEGIN_TIME,plan.amount)
                    .putExtra(CalendarContract.EXTRA_EVENT_END_TIME,plan.amount+3600000L)
                    .putExtra(CalendarContract.Events.TITLE,plan.title);break;
            case WIFI:i=new Intent(Settings.ACTION_WIFI_SETTINGS);break;
            case BT:i=new Intent(Settings.ACTION_BLUETOOTH_SETTINGS);break;
            case DISPLAY:i=new Intent(Settings.ACTION_DISPLAY_SETTINGS);break;
            default:return;
        }
        try{startActivity(i);status("handoff","已交给系统，请在目标应用核对");}
        catch(Exception e){status("idle","本机暂不支持");error("本机没有可接收此任务的应用");}
    }
    void startPad(){
        if(plan==null||acting)return;
        epoch++;acting=true;external=false;index=0;expr="";tag.setText("内置算板");
        preview.removeAllViews();keys.clear();
        LinearLayout pad=stack(false);pad.setBackground(box(PAPER,20));pad(pad,14,14);put(preview,pad,0);
        LinearLayout h=stack(true);put(pad,h,0);cell(h,label(guide?"只指路":"逐键代按",13,DIM,true),true,0);
        progress=label("",13,DIM,false);cell(h,progress,false,0);
        output=label("0",30,INK,true);output.setGravity(Gravity.END);put(pad,output,9);
        beat=label("",14,INK,false);put(pad,beat,7);
        for(String row:new String[]{"789÷","456×","123-",".0=+"}){
            LinearLayout r=stack(true);put(pad,r,6);
            for(char c:row.toCharArray()){
                TextView v=action(String.valueOf(c),INK,BG,()->hit(c,false));v.setTextSize(19);v.setMinHeight(dp(48));
                keys.put(c,v);cell(r,v,true,r.getChildCount()==0?0:6);
            }
        }
        actions=stack(true);put(pad,actions,10);
        halt=action("暂停",INK,PALE,this::toggle);cell(actions,halt,true,0);
        cell(actions,action("■  停止",BRICK,0xffffe7d4,()->stop("手机已停止任务")),true,7);
        scroll.post(()->scroll.smoothScrollTo(0,preview.getTop()-dp(10)));
        next();
    }
    char needed(){return index<plan.value.length()?plan.value.charAt(index):'=';}
    void next(){
        if(!acting||external||dead)return;
        if(!front){stop("离开应用，已停止");return;}
        char c=needed();progress.setText((index+1)+" / "+(plan.value.length()+1));
        for(Map.Entry<Character,TextView> kv:keys.entrySet())
            fill(kv.getValue(),kv.getKey()==c?ORANGE:BG,13);
        status(guide?"hint":"running",(guide?"请按  ":"下一键  ")+c+"     ·     "+plan.value);
        if(!guide){
            int id=epoch;
            ui.postDelayed(()->{if(id==epoch&&acting&&front&&phase.equals("running"))hit(c,true);},570);
        }
    }
    void hit(char c,boolean fromPilot){
        if(!acting||external||phase.equals("paused"))return;
        if(!fromPilot&&!guide){epoch++;guide=true;}
        if(c!=needed()){status("hint","先按 "+needed()+"，或点停止接管");return;}
        if(c=='='){
            if(!expr.equals(plan.value)){stop("算式变化，已停止");return;}
            output.setText(plan.result());finishPad(true,"已完成  ·  "+plan.value);return;
        }
        expr+=c;output.setText(expr);index++;next();
    }
    void toggle(){
        if(!acting||external)return;
        if("paused".equals(phase)){halt.setText("暂停");next();}
        else{epoch++;halt.setText("继续");status("paused","已暂停，等待你继续");}
    }
    void finishPad(boolean ok,String msg){
        tag.setText(ok?"计算完成":"已停止");
        epoch++;acting=false;external=false;status(ok?"done":"stopped",msg);
        for(TextView key:keys.values()){key.setEnabled(false);fill(key,BG,12);}
        if(actions!=null){actions.removeAllViews();
            cell(actions,action("修改指令",INK,PALE,()->{showPreview();scroll.smoothScrollTo(0,0);}),true,0);
            cell(actions,action("再试一次",PAPER,INK,this::showPreview),true,8);}
        if(ok&&plan.isShare()){
            Plan.Share split=plan.share();
            beat.setText(split.note()+"\n合计 "+split.total()+" 元  ·  可以说「改成四个人」");
        }
    }
    void systemCalculator(){
        if(acting||plan==null)return;
        if(Pilot.active==null){
            new AlertDialog.Builder(this).setTitle("使用系统计算器")
                .setMessage("需手动开启「松手 · 计算器引导」。它只在本次指令中核对计算器的算式和按键。可以随时关闭。内置算板不需要此权限。")
                .setPositiveButton("打开设置",(d,w)->{try{startActivity(new Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS));}catch(Exception e){error("系统不支持此入口");}})
                .setNegativeButton("取消",null).show();return;
        }
        for(String pkg:Pilot.SUPPORTED){
            Intent i=getPackageManager().getLaunchIntentForPackage(pkg);if(i==null)continue;
            try{
                startActivity(i);acting=true;external=true;
                status("opening","正在查看计算器");
                Pilot.active.runPlan(this,plan,pkg,guide);return;
            }catch(RuntimeException ignored){acting=false;external=false;}
        }
        error("没有适配的计算器，请用内置算板");
    }
    void externalProgress(int i,char key){
        index=i;status(guide?"hint":"running",(guide?"请按 ":"下一键 ")+key);
    }
    void externalEnd(boolean ok,String why){
        if(dead)return;
        epoch++;acting=false;external=false;
        status(ok?"done":"stopped",why);
        Toast.makeText(this,why,Toast.LENGTH_SHORT).show();
    }
    void stop(String why){
        epoch++;
        if("screen".equals(phase)||"review".equals(phase)||"capture".equals(phase)||"understand".equals(phase)){closePanel();announce(why);}
        if(routing){if(Wayfinder.active!=null&&Wayfinder.active.has(this)){Wayfinder.active.finish(why,false);return;}routing=remoteRoute=false;routeAdvice=null;}
        if(external&&Pilot.active!=null&&Pilot.active.has(this)){Pilot.active.finish(false,why);return;}
        if(acting&&!external)finishPad(false,why);
        else {external=false;acting=false;status("stopped",why);}
    }
    void disconnect(){
        Link l=link;link=null;paired=false;
        remoteOffer=remoteRoute=false;
        if(boardPermit!=null)boardPermit.setChecked(false);
        if(l!=null){new Thread(l::close,"pd-close").start();}
        board.setText("连接松果");Home.refresh(this);
    }
    void pair(){
        if(link!=null){
            AlertDialog.Builder panel=new AlertDialog.Builder(this).setTitle("松果 CAM 已连接")
                .setMessage(acting?"断开连接会停止正在运行的任务。":"镜头自检会用橙色圆点检查手机和镜头的摆位，无需模型或悬浮显示权限。开始自检将收起当前任务。")
                .setNeutralButton("断开连接",(d,w)->{stop("已停止并断开");disconnect();})
                .setNegativeButton("返回",null);
            if(!acting&&paired)panel.setPositiveButton("镜头自检",(d,w)->LensCheck.begin(this));
            panel.show();return;
        }
        showPairing(Pairing::tls,null,null);
    }
    void showPairing(Link.Identity identity,char[] password,String address){
        if(dead||link!=null||!front)return;
        LinearLayout wrap=stack(false);pad(wrap,16,12);
        connectNote=label("正在准备一次性配对码…",14,INK,false);put(wrap,connectNote,2);
        codeView=new ImageView(this);codeView.setAdjustViewBounds(true);
        codeView.setContentDescription("仅供你的松果 CAM 扫描的一次性配对码");put(wrap,codeView,8);
        put(wrap,label("两台设备连接同一 Wi-Fi。请勿分享此码，连接有效期最长 30 分钟。",12,DIM,false),9);
        pairing=new AlertDialog.Builder(this).setTitle("让松果扫这个码").setView(wrap).setNegativeButton("取消",null).create();
        ImageView displayedCode=codeView;
        pairing.setOnDismissListener(d->{
            displayedCode.setImageDrawable(null);
            if(pairing==d&&!paired)disconnect();
        });
        pairing.getWindow().addFlags(WindowManager.LayoutParams.FLAG_SECURE);pairing.show();
        AtomicReference<Link> ref=new AtomicReference<>();
        Link.Host listener=new Link.Host(){
            public void code(String q){
                Bitmap bmp=Pairing.render(q);
                ui.post(()->{if(link==ref.get()&&!dead){codeView.setImageBitmap(bmp);connectNote.setText("在松果打开 Dive Live 扫码，2 分钟有效");}});
            }
            public void connected(){
                ui.post(()->{if(link==ref.get()&&!dead){
                    paired=true;board.setText("● 松果在线");pairing.dismiss();Home.refresh(Main.this);
                    if(shot!=null&&"review".equals(phase))shot.draw(Main.this);
                    else if(finder!=null&&"review".equals(phase))finder.render(null,"已配对。确认后可以只发送这句话。");
                    else announce("已连接。点右上角「松果在线」可做镜头自检。");
                }});
            }
            public String exchange(String msg)throws Exception{
                JSONObject obj=new JSONObject(msg);
                FutureTask<String> f=new FutureTask<>(()->{
                    if(dead||link!=ref.get()||!paired)throw new IllegalStateException();
                    return command(obj);
                });ui.post(f);
                try{return f.get(1200,TimeUnit.MILLISECONDS);}finally{f.cancel(false);}
            }
            public void ended(String why){
                ui.post(()->{if(link==ref.get()&&!dead){
                    boolean lost=paired;disconnect();if((voiceRevision>=0||acting||lens!=null||"screen".equals(phase)||"capture".equals(phase)||"understand".equals(phase))&&lost)stop("连接中断，已停止");
                    if(pairing!=null)pairing.dismiss();announce(why);
                }});
            }
        };
        link=new Link(listener,identity,password,address);ref.set(link);new Thread(link,"pd-link").start();
    }
    String command(JSONObject cmd)throws Exception{
        String op=cmd.optString("op");String ack="ok";
        if(op.equals("stop")){stop("松果已停止任务");}
        else if(op.equals("probe")||op.equals("newDot")){
            if(lens==null||!"calibrate".equals(phase)||!lens.accept(cmd))ack="stale";
        }
        else if(op.equals("setting")){
            if(finder==null||!finder.answer(cmd))ack="stale";
        }
        else if(op.equals("mark")||op.equals("step")){
            if(optics==null||!paired||!"screen".equals(phase)||cmd.optLong("revision",-1)!=revision||
                    !optics.receive(cmd))ack="stale";
        }
        else if(op.equals("advance")){
            Wayfinder nav=Wayfinder.active;
            if(!routing||!remoteRoute||!paired||nav==null||!nav.has(this)||
               cmd.optLong("revision",-1)!=revision||cmd.optLong("serial",-1)!=turnCode||
               !nav.press(turnCode))ack="stale";
        }
        else if(op.equals("pause")&&acting&&!"paused".equals(phase)){
            if(routing){if(Wayfinder.active!=null&&Wayfinder.active.has(this))Wayfinder.active.hold();}
            else if(external){if(Pilot.active!=null)Pilot.active.pause();status("paused","已暂停，请回手机结束");}
            else toggle();
        }else if(op.equals("suggest")){
            String draft=cmd.optString("draft","");
            if(!front||acting||lens!=null||phase.equals("screen")||phase.equals("editing")||finder!=null||
                    cmd.optLong("revision",-1)!=revision)ack="stale";
            else{
                try{
                    Plan p=Plan.parse(draft,null);
                    if(p.kind!=Plan.Kind.CALC&&p.kind!=Plan.Kind.TIMER&&p.kind!=Plan.Kind.EVENT)throw new IllegalArgumentException();
                    if("capture".equals(phase)&&(shot==null||!shot.accepts(p)))throw new IllegalArgumentException();
                    undoPlan=null;plan=p;edit(p.raw());showPreview();
                    scroll.smoothScrollTo(0,0);tag.setText("松果读图  /  请核对");
                    announce("这是识别建议。核对金额、时间和人数后再操作。");
                }catch(RuntimeException e){ack="invalid";}
            }
        }else if(!op.equals("poll"))ack="ignored";
        return report(new JSONObject().put("ack",ack).put("phase",phase).put("revision",revision)
                .put("front",front).put("busy",acting).put("index",acting?index:0).put("goal",phase.equals("screen")||phase.equals("understand")?goal:"")
                .put("count",acting&&plan!=null?plan.value.length()+1:0)
                .put("hint",acting&&plan!=null?String.valueOf(needed()):"")
                .put("kind",plan==null?"":plan.kind.name())).toString();
    }
    @Override protected void onNewIntent(Intent i){
        super.onNewIntent(i);quickAsk=AskTile.take(i);
        if(front&&quickAsk)checkQuickAsk();
    }
    void checkQuickAsk(){
        if(!quickAsk)return;
        quickAsk=false;
        ui.post(()->{
            if(!front||dead||isFinishing()||pairing!=null&&pairing.isShowing())return;
            if(getSystemService(KeyguardManager.class).isKeyguardLocked())return;
            voice();
        });
    }
    @Override protected void onResume(){
        super.onResume();front=true;
        if(optics!=null)optics.returned();
        checkQuickAsk();
    }
    @Override protected void onPause(){
        front=false;
        if(lens!=null)stop("已离开镜头自检");
        if(acting&&!external)stop("已离开算板，停止代按");
        if("understand".equals(phase))stop("已离开松手，取消本次查找");
        if(optics!=null)optics.departed();
        super.onPause();
    }
    @Override public void onConfigurationChanged(android.content.res.Configuration config){
        super.onConfigurationChanged(config);
        if(optics!=null&&wantPointer)stop("屏幕布局变化，请重新发起看屏指路");
    }
    @Override public void onBackPressed(){if(acting||lens!=null)stop("已停止");else if(preview.getVisibility()==View.VISIBLE){closePanel();status("idle","任务已收起");}else super.onBackPressed();}
    @Override protected void onDestroy(){
        if(acting||optics!=null||lens!=null)stop("应用已关闭");
        dead=true;disconnect();ui.removeCallbacksAndMessages(null);
        if(pairing!=null&&pairing.isShowing())pairing.dismiss();super.onDestroy();
    }
}
