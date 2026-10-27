"""Administrator-only database backup and restore endpoints."""
from datetime import datetime, timezone

from flask import Blueprint, current_app, flash, redirect, render_template, request, send_file, url_for
from flask_login import current_user
from sqlalchemy.exc import SQLAlchemyError

from .auth import admin_required
from .database_backup import BackupError, export_backup, restore_backup
from .db import get_engine


bp = Blueprint('backups', __name__, url_prefix='/admin/backups')


@bp.get('')
@admin_required
def index():
    response = current_app.make_response(render_template('backups.html', event=None))
    response.headers['Cache-Control'] = 'no-store'
    return response


@bp.post('/export')
@admin_required
def export():
    try:
        dump = export_backup(get_engine())
    except (BackupError, SQLAlchemyError):
        current_app.logger.warning('database_backup_export_failed', extra={'user_id': current_user.id})
        flash('Backup could not be created. Check database readiness and try again.', 'error')
        return redirect(url_for('backups.index'))
    response = send_file(dump, mimetype='application/sql', as_attachment=True,
                         download_name='b1g-backup-{}.sql'.format(datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')))
    response.headers['Cache-Control'] = 'no-store'
    response.call_on_close(dump.close)
    current_app.logger.info('database_backup_exported', extra={'user_id': current_user.id})
    return response


@bp.post('/restore')
@admin_required
def restore():
    upload = request.files.get('dump')
    if request.form.get('confirmation') != 'RESTORE' or not upload or not upload.filename.lower().endswith('.sql'):
        flash('Select a .sql backup and type RESTORE to confirm replacement.', 'error')
        return redirect(url_for('backups.index'))
    try:
        counts, cleared = restore_backup(get_engine(), upload.stream,
                                         clear_missing_users=request.form.get('clear_missing_users') == 'yes')
    except BackupError as error:
        flash(str(error), 'error')
    except (ValueError, UnicodeError, KeyError, TypeError, SQLAlchemyError):
        current_app.logger.warning('database_restore_failed', extra={'user_id': current_user.id})
        flash('Restore failed validation or database constraints. All changes were rolled back.', 'error')
    else:
        current_app.logger.info('database_restored', extra={'user_id': current_user.id, 'tables': len(counts), 'records': sum(counts.values())})
        flash('Restored {:,} records across {} tables. Existing users were preserved.'.format(sum(counts.values()), len(counts)), 'success')
        if cleared:
            flash('{} references to missing user accounts were cleared; audit names were preserved.'.format(cleared), 'success')
    return redirect(url_for('backups.index'))
