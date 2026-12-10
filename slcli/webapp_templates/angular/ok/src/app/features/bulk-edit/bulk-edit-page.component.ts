import { AfterViewInit, Component, ElementRef, OnDestroy, ViewChild } from '@angular/core';
import { mountBulkEdit } from '../../bulk-edit/mount';

@Component({
  selector: 'sl-bulk-edit-page',
  standalone: true,
  template: '<div #editor></div>',
})
export class BulkEditPageComponent implements AfterViewInit, OnDestroy {
  @ViewChild('editor', { static: true }) private editor!: ElementRef<HTMLElement>;
  private dispose?: () => void;

  ngAfterViewInit(): void {
    this.dispose = mountBulkEdit(this.editor.nativeElement);
  }

  ngOnDestroy(): void {
    this.dispose?.();
  }
}
