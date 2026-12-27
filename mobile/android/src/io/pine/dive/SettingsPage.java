package io.pine.dive;

import android.graphics.Rect;
import android.os.Build;
import android.view.accessibility.AccessibilityNodeInfo;
import java.util.*;

/** Read a short allowlist of Settings labels. No screenshots, editable fields or stored node trees. */
final class SettingsPage {
    static final String PACKAGE="com.android.settings";
    private final Map<String,AccessibilityNodeInfo> actions=new HashMap<>();
    private final List<Token> tokens=new ArrayList<>();
    final Journey.Page page;
    private int count;
    private final int screenWidth,screenHeight;
    private final int toolbarEdge;
    private static final class Container {
        AccessibilityNodeInfo element;
        boolean control,invalid;
        int labels;
        Container(AccessibilityNodeInfo n){element=n;}
    }
    private static final class Token {
        String text;
        Rect bounds;
        Container area;
        boolean heading,knownId,control;
    }
    SettingsPage(AccessibilityNodeInfo root,int width,int height,int headHeight){
        screenWidth=width;screenHeight=height;toolbarEdge=headHeight;
        page=new Journey.Page(root.getWindowId());
        walk(root,0,null,false);
        for(Token t:tokens){
            boolean touch=false;
            Container c=t.area;
            boolean decision=t.control;
            if(c!=null){
                decision|=c.control;
                Rect r=new Rect();
                c.element.getBoundsInScreen(r);
                touch=t.knownId&&!decision&&!c.invalid&&c.labels==1&&
                        r.contains(t.bounds.centerX(),t.bounds.centerY())&&
                        r.height()<=Math.max(toolbarEdge*2,t.bounds.height()*4)&&
                        r.width()<=width&&r.top>=0&&r.bottom<=height&&r.left>=0&&r.right<=width;
            }
            Journey.Row row=new Journey.Row(t.text,t.bounds.left,t.bounds.top,t.bounds.right,t.bounds.bottom,
                    t.heading,touch,decision);
            if(row.advance){
                if(actions.put(row.stamp(),c.element)!=null)page.sensitive=true;
            }
            page.visible.add(row);
        }
    }
    static boolean isSettings(AccessibilityNodeInfo n){
        return n!=null&&PACKAGE.contentEquals(Objects.toString(n.getPackageName(),""));
    }
    static boolean blocked(AccessibilityNodeInfo n){
        return n.isPassword()||n.isEditable()||(Build.VERSION.SDK_INT>=34&&n.isAccessibilityDataSensitive());
    }
    static boolean control(AccessibilityNodeInfo n){
        String cls=Objects.toString(n.getClassName(),"");
        return n.isCheckable()||n.getRangeInfo()!=null||cls.endsWith("Switch")||cls.endsWith("CheckBox")
                ||cls.endsWith("SeekBar")||cls.endsWith("RadioButton")||cls.endsWith("ToggleButton");
    }
    private void walk(AccessibilityNodeInfo n,int depth,Container parent,boolean toolBar){
        if(n==null||page.sensitive||!n.isVisibleToUser())return;
        if(++count>360||depth>35||!isSettings(n)||blocked(n)||n.getWindowId()!=page.window){
            page.sensitive=true;return;
        }
        String cls=Objects.toString(n.getClassName(),"");
        boolean decision=control(n);
        if(n.isCheckable()||cls.endsWith("RadioButton"))page.hasChoices=true;
        if(n.getRangeInfo()!=null||cls.endsWith("SeekBar"))page.hasSlider=true;
        if(n.isScrollable())page.scrollable=true;
        if(parent!=null&&decision)parent.control=true;
        Container row=parent;
        if(n.isClickable()&&!n.isScrollable()){
            if(parent!=null)parent.invalid=true;
            row=new Container(n);
            row.invalid=parent!=null||!n.isEnabled()||n.isLongClickable()||n.isDismissable()
                    ||cls.endsWith("Button")||cls.endsWith("ImageView");
        }
        if(row!=null&&decision)row.control=true;
        String id=Objects.toString(n.getViewIdResourceName(),"");
        boolean header=toolBar||cls.endsWith("Toolbar")||id.endsWith("/action_bar")||
                id.endsWith("/collapsing_toolbar")||id.endsWith("/toolbar");
        Rect pos=new Rect();n.getBoundsInScreen(pos);
        boolean heading=header||(Build.VERSION.SDK_INT>=28&&n.isHeading())||id.endsWith("/action_bar_title")||
                (row==null&&!decision&&pos.bottom<=toolbarEdge&&pos.top>=0&&!n.isScrollable());
        CharSequence raw=n.getText();
        if(raw==null||raw.length()==0)raw=n.getContentDescription();
        if(raw!=null&&raw.length()<=64){
            String t=raw.toString().trim();
            if(heading&&Journey.SENSITIVE.matcher(t).find()){page.sensitive=true;return;}
            if(Journey.relevant(t)&&pos.intersect(0,0,screenWidth,screenHeight)&&!pos.isEmpty()){
                Token token=new Token();
                token.text=t;token.heading=heading;token.bounds=pos;token.area=row;token.control=decision;
                token.knownId=(id.equals("android:id/title")||id.equals(PACKAGE+":id/title")
                        ||id.equals(PACKAGE+":id/title_text"))&&n.isEnabled()&&n.getText()!=null;
                tokens.add(token);
                // A passive duration summary (e.g. "30 秒") belongs to the entry, not a second button.
                if(row!=null&&!(id.endsWith(":id/summary")&&!decision&&!n.isClickable()&&
                        Journey.DURATION.matcher(Journey.norm(t)).matches()))row.labels++;
            }
        }
        int children=n.getChildCount();
        if(children>160){page.sensitive=true;return;}
        for(int i=0;i<children;i++)walk(n.getChild(i),depth+1,row,header);
    }
    boolean click(Journey.Row exact){
        AccessibilityNodeInfo n=actions.get(exact.stamp());
        if(n==null||page.sensitive||!exact.advance||!n.refresh()||!isSettings(n)||blocked(n)
                ||!n.isVisibleToUser()||!n.isEnabled()||!n.isClickable()||control(n)||n.getWindowId()!=page.window)return false;
        Rect r=new Rect();n.getBoundsInScreen(r);
        return r.contains((exact.x1+exact.x2)/2,(exact.y1+exact.y2)/2)&&n.performAction(AccessibilityNodeInfo.ACTION_CLICK);
    }
}
