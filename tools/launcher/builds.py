"""Probable build card: path chips, then start, ordered core, boots and the items most bought after it."""
import tkinter as tk

from tools.ui import theme


def share(value):
    return '—' if value is None else ('<1%' if 0<value<.01 else f'{round(value*100)}%')


class Tooltip:
    """Item name on hover, as the spell icons do."""
    def __init__(self,widget,text):
        self.widget,self.text,self.tip,self.pending=widget,text,None,None
        widget.bind('<Enter>',self.enter,add='+');widget.bind('<Leave>',self.hide,add='+')
        widget.bind('<Destroy>',self.hide,add='+')

    def enter(self,event=None):
        self.hide();self.pending=self.widget.after(350,self.show)

    def show(self):
        self.pending=None
        if not self.widget.winfo_viewable():return
        tip=self.tip=tk.Toplevel(self.widget)
        tip.withdraw();tip.overrideredirect(True);tip.attributes('-topmost',True)
        tk.Label(tip,text=self.text,bg=theme.CONTROL,fg=theme.TEXT,font=(theme.TEXT_FONT,9),padx=8,pady=4).pack()
        tip.geometry(f'+{self.widget.winfo_rootx()}+{self.widget.winfo_rooty()+self.widget.winfo_height()+5}')
        tip.deiconify()

    def hide(self,event=None):
        if self.pending:
            try:self.widget.after_cancel(self.pending)
            except tk.TclError:pass
            self.pending=None
        if self.tip and self.tip.winfo_exists():self.tip.destroy()
        self.tip=None


class BuildCard(tk.Frame):
    """Lists the champion's paths (as the importer has them) and the chosen path's ARAMKit build.

    Shares are each item's part of the route's games, never a joint six-item build; the core keeps
    the route's purchase order, the items after it are ranked by sample without a slot order."""
    GROUPS=('Início','Núcleo','Botas','Depois')

    def __init__(self,parent,portraits,name_of,*,per_row=4,chips_per_row=6,size=26,title=None):
        super().__init__(parent,bg=parent.cget('bg'))
        self.portraits,self.name_of,self.per_row,self.size=portraits,name_of,per_row,size
        self.chips_per_row,self.title=chips_per_row,title
        self.champion=None;self.chosen={};self.summary='';self.tooltips=[]
        self.chips=tk.Frame(self,bg=self.cget('bg'));self.chips.pack(fill='x')
        self.body=tk.Frame(self,bg=self.cget('bg'));self.body.pack(fill='x',pady=(theme.SPACE['sm'],0))
        self.note=tk.Label(self,text='',bg=self.cget('bg'),fg=theme.MUTED,font=(theme.TEXT_FONT,8),anchor='w')
        self.note.pack(fill='x',pady=(theme.SPACE['xs'],0))
        self.chip_widgets={}

    def set(self,champion):
        self.champion=champion or {}
        paths=list(self.champion.get('paths',[]))
        self.summary=' · '.join(paths) or 'Sem caminho disponível'
        ident=self.champion.get('id')
        if self.chosen.get(ident) not in paths:
            builds=self.champion.get('builds',[])
            self.chosen[ident]=builds[0]['path'] if builds else (paths[0] if paths else None)
        self.render()

    def choose(self,path):
        self.chosen[self.champion.get('id')]=path
        self.render()

    def clear(self,frame):
        for child in frame.winfo_children():child.destroy()

    def render(self):
        for tip in self.tooltips:tip.hide()
        self.tooltips=[]
        self.clear(self.chips);self.clear(self.body);self.chip_widgets={}
        bg=self.cget('bg');paths=self.champion.get('paths',[])
        builds={b['path']:b for b in self.champion.get('builds',[])}
        popularity=self.champion.get('path_popularity',{})
        chosen=self.chosen.get(self.champion.get('id'))
        offset=0
        if self.title:
            # A compact card keeps its heading on the chips' line to save a row.
            tk.Label(self.chips,text=self.title,bg=bg,fg=theme.MUTED,font=(theme.TEXT_FONT,9)).grid(
                row=0,column=0,sticky='w',padx=(0,theme.SPACE['sm']),pady=(0,theme.SPACE['xs']))
            offset=1
        if not paths:
            tk.Label(self.chips,text='Sem caminho disponível',bg=bg,fg=theme.MUTED,font=(theme.TEXT_FONT,10)).grid(
                row=0,column=offset,sticky='w')
        for index,path in enumerate(paths):
            active=path==chosen
            text=path+(f'  {popularity[path]}' if popularity.get(path) else '')
            chip=tk.Label(self.chips,text=text,bg=theme.SELECTED if active else theme.RAISED,
                          fg=theme.TEXT if active else theme.MUTED,font=(theme.TEXT_FONT,9,'bold' if active else 'normal'),
                          padx=theme.SPACE['sm'],pady=2,cursor='hand2')
            # Champions with five or six paths wrap instead of widening the panel.
            chip.grid(row=index//self.chips_per_row,column=offset+index%self.chips_per_row,sticky='w',
                      padx=(0,theme.SPACE['xs']),pady=(0,theme.SPACE['xs']))
            chip.bind('<Button-1>',lambda e,p=path:self.choose(p))
            if popularity.get(path):
                self.tooltips.append(Tooltip(chip,f'{popularity[path]} das partidas do campeão neste caminho'))
            self.chip_widgets[path]=chip
        build=builds.get(chosen)
        if not paths or 'builds' not in self.champion:
            # A data pack older than the probable builds: undefined, not "no route".
            self.note.configure(text='')
            return
        if not build:
            tk.Label(self.body,text='Sem rota do ARAMKit neste caminho',bg=bg,fg=theme.MUTED,
                     font=(theme.TEXT_FONT,9)).pack(anchor='w')
            self.note.configure(text='')
            return
        for index,group in enumerate(self.GROUPS):
            frame=tk.Frame(self.body,bg=bg)
            frame.grid(row=index//self.per_row,column=index%self.per_row,sticky='nw',
                       padx=(0,theme.SPACE['lg']),pady=(0,theme.SPACE['xs']))
            tk.Label(frame,text=group,bg=bg,fg=theme.MUTED,font=(theme.TEXT_FONT,8),anchor='w').grid(
                row=0,column=0,columnspan=8,sticky='w')
            getattr(self,'group_'+('start','core','boots','after')[index])(frame,build)
        sample=build.get('route_sample')
        games=f'{sample:,}'.replace(',','.') if sample is not None else '—'
        self.note.configure(text=f'ARAMKit · patch {build.get("patch") or "—"} · % de {games} partidas desta rota')

    def icon(self,frame,column,ident,label=None):
        bg=frame.cget('bg')
        image=tk.Label(frame,image=self.portraits.item_photo(ident,self.size),bg=bg,borderwidth=0)
        image.grid(row=1,column=column,padx=(0,3))
        self.tooltips.append(Tooltip(image,self.name_of(ident)))
        if label is not None:
            tk.Label(frame,text=label,bg=bg,fg=theme.TEXT,font=(theme.number_font(frame),8)).grid(row=2,column=column,padx=(0,3))
        return image

    def group_start(self,frame,build):
        column=0
        for item in build['starters']:
            self.icon(frame,column,item['id'],f'×{item["count"]}' if item['count']>1 else None);column+=1
        if not build['starters']:
            tk.Label(frame,text='—',bg=frame.cget('bg'),fg=theme.MUTED).grid(row=1,column=0)

    def group_core(self,frame,build):
        column=0
        for index,ident in enumerate(build['core']):
            if index:
                tk.Label(frame,text='›',bg=frame.cget('bg'),fg=theme.MUTED,font=(theme.TEXT_FONT,10)).grid(row=1,column=column)
                column+=1
            self.icon(frame,column,ident);column+=1

    def group_boots(self,frame,build):
        boots=build.get('boots')
        if boots:self.icon(frame,0,boots['id'],share(boots.get('pick_rate')))
        if build.get('no_boots_rate') is not None:
            tk.Label(frame,text=f'sem botas\n{share(build["no_boots_rate"])}',bg=frame.cget('bg'),fg=theme.MUTED,
                     font=(theme.TEXT_FONT,8),justify='left').grid(row=1,column=1,rowspan=2,sticky='w',padx=(2,0))
        if not boots and build.get('no_boots_rate') is None:
            tk.Label(frame,text='—',bg=frame.cget('bg'),fg=theme.MUTED).grid(row=1,column=0)

    def group_after(self,frame,build):
        for column,item in enumerate(build['later']):
            self.icon(frame,column,item['id'],share(item.get('pick_rate')))
        if not build['later']:
            tk.Label(frame,text='—',bg=frame.cget('bg'),fg=theme.MUTED).grid(row=1,column=0)
